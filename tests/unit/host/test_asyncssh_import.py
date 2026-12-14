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
before asking ``find_library``) and refuses the one ``ldconfig -p`` listing
otto runs itself, so every name reaches the cache leg. That is the worst case
(every name a miss) and needs no library, compiler or ``ldconfig`` on the
machine running it.

The listing (``_linker_cache_lookup``'s prefilter) is pinned in process, with
a listing the test writes.
"""

import ctypes.util
import json
import subprocess
import sys

import pytest

from otto.host import _asyncssh
from tests.e2e._otto_subprocess import CHECKOUT_ROOT, coverage_subprocess_env

PROBED_LIBRARIES = [
    "libnettle",
    "libnettle-8",
    "libnettle-9",
    "liboqs",
    "nettle",
    "nettle-8",
    "nettle-9",
    "oqs",
]
"""Every name asyncssh asks ``find_library`` for when none of them resolves.

Pinned so that an asyncssh release probing for something new is seen here: a
new name is a new library whose discovery otto now holds to the linker cache.
"""

DIRECT_LOADS = {
    "darwin": {"libnettle.8.dylib", "libnettle.9.dylib"},
    "linux": {"libnettle.so.8", "libnettle.so.9"},
}
"""What asyncssh loads by absolute path, per platform, before it asks ``find_library``.

It tries each name in the ``lib`` directory of ``sys.prefix`` and of
``sys.base_prefix``. Pinned for the same reason as :data:`PROBED_LIBRARIES`.
"""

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
    assert seen["asked"]["gcc"] == []
    assert seen["asked"]["ld"] == []
    # The one listing the prefilter asks for, never a compiler or a linker.
    assert seen["spawned"] == ["/sbin/ldconfig"]


def test_the_probed_names_are_the_pinned_set() -> None:
    """asyncssh asks for the pinned library names and no others."""
    seen = _run(_RECORD_LEGS + "import otto.host._asyncssh\n" + _REPORT)

    assert seen["asked"]["cache"] == PROBED_LIBRARIES
    assert set(seen["asked"]["direct"]) == DIRECT_LOADS.get(sys.platform, set())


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
    script = (
        _RECORD_LEGS
        + "del ctypes.util._findSoname_ldconfig\n"
        + "ctypes.util.find_library = platform_lookup = recorder('platform')\n"
        + "asked['platform'] = []\n"
        + "import otto.host._asyncssh\n"
        + _REPORT
    )
    seen = _run(script)

    assert seen["loaded"] is True
    assert seen["asked"]["platform"] == PROBED_LIBRARIES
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

    with _asyncssh._linker_cache_lookup(listing=listing):
        names = ("oqs", "liboqs", "nettle-9", "nettle-8", "nettle")
        found = [ctypes.util.find_library(n) for n in names]

    assert found == [None, None, None, None, "libnettle.so.8"]
    assert cache_leg == ["nettle"]
    assert len(listings) == 1


def test_no_listing_leaves_every_name_to_the_cache_leg(cache_leg) -> None:
    """A listing that cannot be had (no ``ldconfig``, a failed run, empty
    output) decides nothing: each name asks the stdlib's leg, as before."""
    with _asyncssh._linker_cache_lookup(listing=lambda: None):
        found = [ctypes.util.find_library(n) for n in ("oqs", "nettle")]

    assert found == [None, "libnettle.so.8"]
    assert cache_leg == ["oqs", "nettle"]


def test_the_listing_runs_only_when_a_name_is_asked(cache_leg) -> None:
    """asyncssh already imported elsewhere looks nothing up: no listing runs."""

    def listing() -> bytes:
        raise AssertionError("listed with no name asked")

    with _asyncssh._linker_cache_lookup(listing=listing):
        pass
