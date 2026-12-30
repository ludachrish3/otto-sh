"""How a unix host reaches the link code: a light slot that ``otto.link`` fills on import."""

import json
import subprocess
import sys

import pytest

from otto.link import host_slot

CORE = [
    "otto.link.manage",
    "otto.link.sitecore",
    "otto.link.host_reads",
    "otto.link.host_form",
    "otto.link.block",
]


def test_a_unix_host_alone_finds_the_slot_filled_and_loads_no_link_core() -> None:
    """Nothing but the host class is imported: no lab, no run, no link command."""
    code = f"""
import json, sys
from otto.host import UnixHost
UnixHost.impairments
before = [name in sys.modules for name in ["otto.link.host_slot", *{CORE!r}]]
from otto.link.host_slot import host_form
found = host_form()
print(json.dumps([before, found.__name__, callable(found.impairments)]))
"""
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    before, loaded, has_verb = json.loads(out.stdout.splitlines()[-1])
    assert before == [True, *[False] * len(CORE)]
    assert (loaded, has_verb) == ("otto.link.host_form", True)


def test_a_slot_nobody_filled_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_slot, "_slot", host_slot._HostFormSlot())
    with pytest.raises(LookupError, match=r"import otto\.link"):
        host_slot.host_form()
