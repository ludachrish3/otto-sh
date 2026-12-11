"""The one recipe made for nc's fan-out: ``put`` of two files with ``concurrency`` on.

nc moves files side by side (``NcFileTransfer.concurrency_limit`` above one), each
on its own port and listener; every other backend this harness models moves one
file at a time or over one channel, so this call is meant for nc. It is made on
every scenario whose backends include nc, on nc alone (``Call.backends``).
"""

from dataclasses import replace
from pathlib import Path
from typing import Any

from ._outcome import Planted, Transfer
from .calls import Call
from .calls_transfer import DATA, DROP, LOCAL_MODE, NESTED, current_world, login_of
from .calls_transfer import calls as transfer_calls
from .double_local import local_dir
from .scenarios import Scenario, UserKind

NAMES = ("first.bin", "second.bin")
"""The two files, each with its own bytes, so a crossed stream shows."""


async def _two_files(host: Any, scenario: Scenario, kind: UserKind | None) -> object:
    """Two new files into ``/tmp`` at once, as the login."""
    out = local_dir() / "out"
    out.mkdir(exist_ok=True)
    sources = []
    expected: dict[str, tuple[bytes, str | None]] = {}
    for name, data in zip(NAMES, (DATA, NESTED), strict=True):
        source = out / name
        source.write_bytes(data)
        source.chmod(LOCAL_MODE)
        sources.append(source)
        expected[f"{DROP}/{name}"] = (data, login_of(scenario))
    before: dict[str, Planted | None] = dict.fromkeys(expected)
    result = await host.put(sources, Path(DROP), concurrency=True)
    return Transfer(result, current_world(), local_dir(), put=expected, before=before)


def calls(scenario: Scenario) -> list[Call]:
    """``put-two-concurrent`` wherever transfer calls are made, on nc alone
    (``Call.backends``): generation lists it as not run where nc is not a backend."""
    if not transfer_calls(scenario):
        return []
    made = Call(
        "put-two-concurrent",
        "put",
        None,
        "concurrent",
        "",
        _two_files,
    )
    return [replace(made, per_backend=True, backends=frozenset({"nc"}))]
