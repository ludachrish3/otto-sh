"""otto's declared versioned formats (dump spec §13): recordable, sampled, light.

The declaration's ``[formats.<name>]`` tables point at literal lists of the
versions otto reads and writes. This runs the real API-dump producer on those
pointers. It also checks two things the dump alone cannot show: every read
version has a frozen sample (and no sample outlives its version), and every
module a pointer names imports nothing beyond the standard library and its
own package chain, ``typing_extensions`` and :data:`_LOADED_BY_A_PACKAGE` excepted.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import api_records, api_regen
from scripts.api_manifest import load_formats
from scripts.import_budget import NON_STDLIB_HELPER
from tests._fixtures.paths import CHECKOUT_ROOT, TESTS_ROOT

MANIFEST = CHECKOUT_ROOT / "api" / "public.toml"
SAMPLES = TESTS_ROOT / "_fixtures" / "formats"
FORMATS = load_formats(MANIFEST)

DECLARED = [
    "check-echo-sentinel",
    "check-report",
    "coverage-capture",
    "coverage-store",
    "coverage-tickets",
    "kmodcov-interface",
    "link-impairment-sentinel",
    "monitor-database",
    "monitor-export",
    "monitor-live-stream",
    "reservations-file",
    "tunnel-sentinel",
]
"""The "yes" rows of dump spec §13.4. A new format is added here and to the declaration together."""

_PROBE = NON_STDLIB_HELPER + (
    "import importlib, json, sys\n"
    "before = set(sys.modules)\n"
    "importlib.import_module(sys.argv[1])\n"
    "print(json.dumps(_non_stdlib(sorted(set(sys.modules) - before))))\n"
)


@pytest.fixture(scope="module")
def recorded() -> "dict[str, api_records.Record]":
    report = api_regen.run_child(
        Path(sys.executable), CHECKOUT_ROOT / "src", [], formats=list(FORMATS.values())
    )
    assert report["refusals"] == []
    assert report["provenance"] == []
    records = [api_records.parse_record(line) for line in report["records"]]
    return api_records.parse_dump(api_records.render_dump(records)).formats


def test_the_declaration_names_every_versioned_format():
    assert sorted(FORMATS) == DECLARED


def test_every_declared_format_is_recorded_without_a_refusal(recorded):
    assert sorted(recorded) == DECLARED


def _encoded(sample: Path) -> str:
    version = int(sample.stem) if sample.stem.isdigit() else sample.stem
    return api_records.encode_value(version, lambda _cls: None)


def test_every_sample_folder_belongs_to_a_format_otto_reads():
    """Removing a format deletes its samples in the same commit (dump spec §13.5).

    The per-format test below walks ``DECLARED``, so it cannot see a folder
    left behind for a format that is no longer declared. Only a read version
    has a sample, so a write-only format has no folder.
    """
    readers = sorted(name for name in DECLARED if FORMATS[name].reads)
    assert sorted(p.name for p in SAMPLES.iterdir() if p.is_dir()) == readers


@pytest.mark.parametrize("name", DECLARED)
def test_each_read_version_has_a_frozen_sample_and_no_sample_outlives_its_version(name, recorded):
    folder = SAMPLES / name
    samples = sorted(_encoded(p) for p in folder.iterdir()) if folder.is_dir() else []
    assert samples == sorted(api_records.split_list(recorded[name].fields[0]))


_LOADED_BY_A_PACKAGE = {"otto.link": "otto.link.host_slot"}
"""What a package of a chain loads itself. Its own imports are judged like the module's."""


def _pointer_modules() -> "list[str]":
    return sorted({p.partition(":")[0] for f in FORMATS.values() for p in (f.reads, f.writes) if p})


@pytest.mark.parametrize("module", _pointer_modules())
def test_each_format_module_imports_only_the_standard_library(module):
    out = subprocess.run(
        [sys.executable, "-c", _PROBE, module],
        capture_output=True,
        text=True,
        check=True,
        cwd=CHECKOUT_ROOT,
    )
    not_stdlib = json.loads(out.stdout)
    parts = module.split(".")
    chain = {".".join(parts[: i + 1]) for i in range(len(parts))}
    chain |= {_LOADED_BY_A_PACKAGE[package] for package in chain & set(_LOADED_BY_A_PACKAGE)}
    otto_extra = [m for m in not_stdlib if m.split(".")[0] == "otto" and m not in chain]
    # ``typing_extensions`` is the typing backport otto's 3.10 floor needs for
    # ``final`` (keyword-only design §4.2); it has no dependencies of its own and
    # is the one package a dependency-light module may import (dump spec §13).
    foreign = [m for m in not_stdlib if m.split(".")[0] not in ("otto", "typing_extensions")]
    assert (otto_extra, foreign) == ([], [])
