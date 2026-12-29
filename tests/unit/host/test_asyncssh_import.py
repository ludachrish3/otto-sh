"""otto's import of asyncssh never starts a compiler to look for a library.

``import asyncssh`` probes for liboqs and nettle with
``ctypes.util.find_library`` while it loads. On glibc Linux that function reads
the dynamic linker's cache first (``ldconfig -p``) and, for a name the cache
does not list, runs ``gcc`` and then ``ld`` to ask them instead. A machine
without liboqs therefore paid two compiler runs and two linker runs on every
command that reached SSH (#659).

:mod:`otto.host._asyncssh` is the one place otto imports asyncssh, and it does
so with the lookup held to the linker cache.

These tests run in a clean subprocess because ``sys.modules`` is
process-global: asyncssh loaded by any earlier test would make the import under
test a no-op. Each one replaces the three legs of the stdlib lookup with
recorders that find nothing, refuses every ``ctypes.CDLL`` load by absolute
path (asyncssh tries nettle in the Python installation's ``lib`` directories
before asking ``find_library``) and refuses any ``ldconfig -p`` listing otto
runs itself, so every name reaches the cache leg. Which names asyncssh asks is
not pinned: it is asyncssh's choice, and what otto holds is that each one goes
to the cache leg. That is the worst case
(every name a miss) and needs no library, compiler or ``ldconfig`` on the
machine running it.

The listing (``_linker_cache_lookup``'s prefilter) is pinned in process, with
a listing the test writes, and so is the check that the prefilter applies only
to a cache leg of the stdlib's shape.
"""

import ctypes.util
import json
import os
import re
import subprocess
import sys

import pytest

from otto.host import _asyncssh
from tests.e2e._otto_subprocess import CHECKOUT_ROOT, coverage_subprocess_env

_RECORD_LEGS = """
import ctypes, ctypes.util, json, os, sys

asked = {"cache": [], "gcc": [], "ld": [], "direct": []}
spawned = []

def recorder(leg):
    def find_nothing(name):
        asked[leg].append(name)
        return None
    return find_nothing

ctypes.util._findSoname_ldconfig = recorder("cache")
ctypes.util._findLib_gcc = recorder("gcc")
ctypes.util._findLib_ld = recorder("ld")

class RefuseByPath(ctypes.CDLL):
    def __init__(self, name, *args, **kwargs):
        if name and os.path.isabs(name):
            asked["direct"].append(os.path.basename(name))
            raise OSError(f"refused by the test: {name}")
        super().__init__(name, *args, **kwargs)

ctypes.CDLL = RefuseByPath

def audit(event, args):
    if event == "subprocess.Popen":
        spawned.append(str(args[0]))
        if str(args[0]).endswith("ldconfig"):
            raise OSError("listing refused by the test")

sys.addaudithook(audit)
platform_lookup = ctypes.util.find_library
"""

_REPORT = """
print(json.dumps({
    "asked": {leg: sorted(names) for leg, names in asked.items()},
    "spawned": spawned,
    "restored": ctypes.util.find_library is platform_lookup,
    "loaded": "asyncssh" in sys.modules,
}))
"""


def _run(script: str) -> dict:
    result = subprocess.run(
        [sys.executable, "-c", script],
        env=coverage_subprocess_env(),
        capture_output=True,
        text=True,
        cwd=str(CHECKOUT_ROOT),
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, (
        f"probe failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_the_connect_path_asks_only_the_linker_cache() -> None:
    """Importing what an SSH connection imports reaches neither gcc nor ld."""
    seen = _run(_RECORD_LEGS + "import otto.host.host_key_client\n" + _REPORT)

    assert seen["loaded"] is True
    assert seen["asked"]["cache"] != []
    assert seen["asked"]["gcc"] == []
    assert seen["asked"]["ld"] == []
    # At most the linker-cache listing, never a compiler or a linker.
    assert set(seen["spawned"]) <= {"/sbin/ldconfig"}


_UNHELD = (
    _RECORD_LEGS
    + "del ctypes.util._findSoname_ldconfig\n"
    + "ctypes.util.find_library = platform_lookup = recorder('platform')\n"
    + "asked['platform'] = []\n"
    + "import otto.host._asyncssh\n"
    + _REPORT
)
"""asyncssh imported where the stdlib has no linker-cache leg: every name it
asks reaches ``find_library`` as the platform has it."""


def test_every_name_asyncssh_asks_goes_to_the_linker_cache() -> None:
    """Every library name asyncssh looks up is answered by the cache leg alone.

    Which names those are is asyncssh's to choose, and a release may probe
    for more: what is held is that each one, whatever it is, reaches the
    cache leg and neither gcc nor ld. The names come from the same asyncssh
    imported with the lookup left as the platform has it (:data:`_UNHELD`).
    """
    held = _run(_RECORD_LEGS + "import otto.host._asyncssh\n" + _REPORT)
    unheld = _run(_UNHELD)

    assert unheld["asked"]["platform"] != []
    assert held["asked"]["cache"] == unheld["asked"]["platform"]
    assert held["asked"]["gcc"] == []
    assert held["asked"]["ld"] == []


def test_the_platform_lookup_is_put_back() -> None:
    """Once asyncssh is loaded, ``ctypes.util.find_library`` is the stdlib's again."""
    seen = _run(_RECORD_LEGS + "import otto.host._asyncssh\n" + _REPORT)

    assert seen["restored"] is True


def test_a_platform_without_the_cache_leg_keeps_its_own_lookup() -> None:
    """Where the stdlib has no linker-cache leg, asyncssh loads through ``find_library`` as is.

    Only the glibc branch of ``ctypes.util`` defines the leg; macOS and the
    BSDs resolve a library without starting a compiler, so there is nothing to
    hold back there.
    """
    seen = _run(_UNHELD)

    assert seen["loaded"] is True
    assert seen["asked"]["platform"] != []
    assert seen["asked"]["cache"] == []
    assert seen["restored"] is True


def test_the_platform_lookup_is_put_back_when_the_import_fails() -> None:
    """An asyncssh import that raises still leaves ``find_library`` the stdlib's."""
    script = (
        _RECORD_LEGS
        + "def refuse(name):\n"
        + "    raise RuntimeError('no lookup')\n"
        + "ctypes.util._findSoname_ldconfig = refuse\n"
        + "try:\n"
        + "    import otto.host._asyncssh\n"
        + "except RuntimeError:\n"
        + "    pass\n"
        + _REPORT
    )
    seen = _run(script)

    assert seen["loaded"] is False
    assert seen["restored"] is True


# ---------------------------------------------------------------------------
# One listing for every name asyncssh asks
# ---------------------------------------------------------------------------

_LISTING = (
    b"1234 libs found in cache `/etc/ld.so.cache'\n"
    b"\tlibnettle.so.8 (libc6,x86-64) => /lib/x86_64-linux-gnu/libnettle.so.8\n"
    b"\tlibc.so.6 (libc6,x86-64) => /lib/x86_64-linux-gnu/libc.so.6\n"
)
"""An ``ldconfig -p`` listing holding nettle 8 and no liboqs."""


def _stdlib_shape(leg: object) -> bool:
    """The recorder below stands for the stdlib's leg, so the premise holds for it."""
    return True


@pytest.fixture
def cache_leg(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the stdlib's cache leg with a recorder that finds ``libnettle.so.8``."""
    asked: list[str] = []

    def leg(name: str) -> str | None:
        asked.append(name)
        return "libnettle.so.8" if name == "nettle" else None

    monkeypatch.setattr(ctypes.util, "_findSoname_ldconfig", leg)
    return asked


def test_a_name_the_listing_lacks_is_answered_without_the_cache_leg(cache_leg) -> None:
    """asyncssh's five lookups ran ``ldconfig -p`` five times; one listing now
    answers every name it does not hold, and only a listed name runs the
    stdlib's own leg, which decides it as before."""
    listings: list[None] = []

    def listing() -> bytes:
        listings.append(None)
        return _LISTING

    with _asyncssh._linker_cache_lookup(listing=listing, premise=_stdlib_shape):
        names = ("oqs", "liboqs", "nettle-9", "nettle-8", "nettle")
        found = [ctypes.util.find_library(n) for n in names]

    assert found == [None, None, None, None, "libnettle.so.8"]
    assert cache_leg == ["nettle"]
    assert len(listings) == 1


def test_no_listing_leaves_every_name_to_the_cache_leg(cache_leg) -> None:
    """A listing that cannot be had (no ``ldconfig``, a failed run, empty
    output) decides nothing: each name asks the stdlib's leg, as before."""
    with _asyncssh._linker_cache_lookup(listing=lambda: None, premise=_stdlib_shape):
        found = [ctypes.util.find_library(n) for n in ("oqs", "nettle")]

    assert found == [None, "libnettle.so.8"]
    assert cache_leg == ["oqs", "nettle"]


def test_the_listing_runs_only_when_a_name_is_asked(cache_leg) -> None:
    """asyncssh already imported elsewhere looks nothing up: no listing runs."""

    def listing() -> bytes:
        raise AssertionError("listed with no name asked")

    with _asyncssh._linker_cache_lookup(listing=listing, premise=_stdlib_shape):
        pass


# ---------------------------------------------------------------------------
# The prefilter stands aside for a cache leg of another shape
# ---------------------------------------------------------------------------


def _leg_of_another_shape(name: str) -> str | None:
    """A cache leg that finds ``oqs.so.1``, a line without ``lib`` before the name.

    Its pattern (``\\s+(%s\\.[^\\s]+)``) is not the stdlib's: a listing can
    lack ``lib<name>.`` and this leg still find the name.
    """
    pattern = os.fsencode(rf"\s+({re.escape(name)}\.[^\s]+)")
    found = re.search(pattern, _LISTING_WITHOUT_LIB)
    return os.fsdecode(found.group(1)) if found else None


_LISTING_WITHOUT_LIB = (
    b"2 libs found in cache `/etc/ld.so.cache'\n"
    b"\toqs.so.1 (libc6,x86-64) => /opt/oqs/oqs.so.1\n"
    b"\tlibc.so.6 (libc6,x86-64) => /lib/x86_64-linux-gnu/libc.so.6\n"
)


def test_a_cache_leg_of_another_shape_decides_every_name(monkeypatch) -> None:
    """The prefilter answers ``None`` for a name only on the premise that the
    leg's pattern needs ``lib<name>.``. A leg that does not (a CPython that
    changed its private ``_findSoname_ldconfig``) is asked every name, so no
    library it would find is lost."""
    monkeypatch.setattr(ctypes.util, "_findSoname_ldconfig", _leg_of_another_shape)

    with _asyncssh._linker_cache_lookup(listing=lambda: _LISTING_WITHOUT_LIB):
        found = ctypes.util.find_library("oqs")

    assert found == "oqs.so.1"


def _stdlib_shaped_leg(name: str) -> str | None:
    """The stdlib's leg as CPython 3.10 to 3.15 write it, finding nothing."""
    import subprocess as sp

    abi_type = "libc6,x86-64"
    regex = r"\s+(lib%s\.[^\s]+)\s+\(%s"
    regex = os.fsencode(regex % (re.escape(name), abi_type))
    try:
        with sp.Popen(
            ["/sbin/ldconfig", "-p"],
            stdin=sp.DEVNULL,
            stderr=sp.DEVNULL,
            stdout=sp.PIPE,
            env={"LC_ALL": "C", "LANG": "C"},
        ) as p:
            res = re.search(regex, p.stdout.read() if p.stdout else b"")
            if res:
                return os.fsdecode(res.group(1))
    except OSError:
        pass
    return None


def _shape(*parts: object) -> None:
    """Stand-in for a leg's body: the fakes below differ only in the constants
    and names their code holds, which is all the premise check reads."""


def _template_changed(name: str) -> None:
    # No "lib": a match need not hold lib<name>.
    _shape(r"\s+(%s\.[^\s]+)\s+\(%s", re.escape(name), "/sbin/ldconfig", "-p")


def _second_pattern(name: str) -> None:
    _shape(
        r"\s+(lib%s\.[^\s]+)\s+\(%s", r"\s+(%s\.so[^\s]*)", re.escape(name), "/sbin/ldconfig", "-p"
    )


def _another_listing(name: str) -> None:
    _shape(r"\s+(lib%s\.[^\s]+)\s+\(%s", re.escape(name), "/sbin/ldconfig", "--print-cache")


def _name_unescaped(name: str) -> None:
    _shape(r"\s+(lib%s\.[^\s]+)\s+\(%s", name, "/sbin/ldconfig", "-p")


@pytest.mark.parametrize(
    ("leg", "premise_holds"),
    [
        (_stdlib_shaped_leg, True),
        (_template_changed, False),
        (_second_pattern, False),
        (_another_listing, False),
        (_name_unescaped, False),
        (len, False),  # no Python code to read at all
    ],
    ids=[
        "stdlib-shape",
        "template-changed",
        "second-pattern",
        "another-listing",
        "name-unescaped",
        "builtin",
    ],
)
def test_the_premise_is_read_from_the_legs_own_code(leg, premise_holds) -> None:
    """The prefilter's premise is checked on the leg's compiled code: one
    pattern, the stdlib's ``lib%s\\.`` template over an escaped name, searched
    in the very listing otto takes. Anything else is another shape."""
    assert _asyncssh._leg_needs_lib_name(leg) is premise_holds


def test_this_pythons_own_cache_leg_is_the_known_shape() -> None:
    """Where this CPython has the glibc cache leg, the prefilter applies to it.

    A CPython that rewrites the leg fails here, which is the signal to read
    the new leg and teach :func:`otto.host._asyncssh._leg_needs_lib_name` its
    shape; until then the prefilter stands aside and nothing is lost.
    """
    leg = getattr(ctypes.util, "_findSoname_ldconfig", None)
    assert leg is None or _asyncssh._leg_needs_lib_name(leg)
