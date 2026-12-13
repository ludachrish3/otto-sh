"""``otto.version``: the version is resolved once per process, when first asked (#455).

Importing the module reads no metadata (the import contract for it is a row of
``tests/unit/test_import_contracts.py``); these tests hold what
:func:`~otto.version.get_version` answers and how often it asks.
"""

import importlib.metadata as md
import json
import subprocess
import sys

import pytest

import otto.version as version_module
from otto.version import get_version
from tests._fixtures.paths import CHECKOUT_ROOT


@pytest.fixture
def unresolved(monkeypatch):
    """``get_version`` as a fresh process has it, with nothing resolved yet.

    An earlier test on this worker has usually asked already. The process's
    own answer is put back afterwards.
    """
    monkeypatch.setattr(version_module, "_resolved", [])


@pytest.fixture
def lookups(monkeypatch):
    """Every name ``importlib.metadata.version`` is asked for, in order."""
    asked: list[str] = []
    real = md.version

    def counting(name: str) -> str:
        asked.append(name)
        return real(name)

    monkeypatch.setattr(md, "version", counting)
    return asked


def test_the_version_is_the_installed_distributions(unresolved):
    """An editable install and a wheel install answer alike: whatever the metadata says."""
    assert get_version() == md.version("otto-sh")


def test_the_metadata_is_asked_once_per_process(unresolved, lookups):
    first = get_version()
    assert [get_version(), get_version()] == [first, first]
    assert lookups == ["otto-sh"]


def test_a_lookup_replaced_after_import_is_the_one_asked(unresolved, monkeypatch):
    """The lookup is read when the version is asked for, not when this module was imported.

    ``tests/unit/test_import_needs_no_dist_metadata.py`` replaces it before
    importing otto; a caller that does so afterwards is honoured as well.
    """
    monkeypatch.setattr(md, "version", lambda name: f"9.9.9+{name}")
    assert get_version() == "9.9.9+otto-sh"


def test_a_missing_distribution_raises_on_every_call_and_keeps_nothing(unresolved, monkeypatch):
    """Otto imported from a bare source tree: the error is the metadata library's own."""
    real = md.version
    asked: list[str] = []

    def missing(name: str) -> str:
        asked.append(name)
        raise md.PackageNotFoundError(name)

    monkeypatch.setattr(md, "version", missing)
    for _ in range(2):
        with pytest.raises(md.PackageNotFoundError):
            get_version()
    assert asked == ["otto-sh", "otto-sh"]

    # Nothing was kept from the failures: once the distribution is there, it answers.
    monkeypatch.setattr(md, "version", real)
    assert get_version() == real("otto-sh")


_SCHEMA_CHILD = """\
import importlib.metadata as md
import json

asked = []
real = md.version

def counting(name):
    asked.append(name)
    return real(name)

md.version = counting

from otto.models.jsonschema import build_schemas

docs = build_schemas(builtins_only=True)
stamps = sorted({doc["x-otto-version"] for doc in docs.values()})
result = {"asked": asked, "documents": len(docs), "stamps": stamps, "real": real("otto-sh")}
print(json.dumps(result))
"""


def test_schema_export_asks_for_the_version_once():
    """Every schema document carries the stamp; the metadata is read for the first alone.

    A fresh interpreter, so the count is the command's own: ``otto schema
    export`` used to open the installed ``METADATA`` file once per document.
    """
    done = subprocess.run(
        [sys.executable, "-c", _SCHEMA_CHILD],
        capture_output=True,
        text=True,
        cwd=CHECKOUT_ROOT,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout.splitlines()[-1])
    assert result["documents"] > 1
    assert result["stamps"] == [result["real"]]
    assert result["asked"].count("otto-sh") == 1, result["asked"]
