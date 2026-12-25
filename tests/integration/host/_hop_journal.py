"""The guest's own journal on its hop, shared by the bed tests that judge it.

``test_console_release_bed`` (#386) and ``test_console_put_logs_nothing_bed``
(#972) both read what a Zephyr guest logged during a run from the hop's
journal, for the guest's own systemd unit only. The guest-to-unit table and
:class:`HopJournal` live here once; neither test restates them.
"""

import shlex

import pytest

# Private, but the lab tooling's, and already imported this way by
# tests/integration/host/conftest.py: the one password-SSH invocation otto's own tests use.
from scripts.lab_health import _run_ssh
from tests._fixtures.console_release_arms import JournalEntry, parse_journal_json
from tests.conftest import (
    _ZEPHYR_BACKEND_NE as _BACKEND_NE,
)
from tests.conftest import (
    EMBEDDED_BACKENDS,
    embedded_param_id,
    host_data,
)
from tests.integration.host.conftest import _hop_ssh_target

# The guests on the telnet term. A guest whose only term is ``console`` sits
# behind ser2net, whose release #761's bed run re-checks.
TELNET_GUESTS: list[str] = [
    b for b in EMBEDDED_BACKENDS if host_data(_BACKEND_NE[b]).get("valid_terms") != ["console"]
]

# Each telnet guest's systemd unit on its hop, from docs/contributing.md's
# Zephyr guest table (scripts/bed/guests/zephyr.sh names them zephyr-qemu-<cfg>.service).
# The repository has no code-level guest-to-unit mapping, and the console-wedge
# capture in tests/integration/host/conftest.py reads the whole
# ``zephyr-qemu-*`` glob for that reason. This test needs the guest's OWN
# unit, because other guests' lines are not its verdict. A stale entry cannot
# pass quietly: every arm first checks on the hop that its unit is active.
GUEST_UNITS: dict[str, str] = {
    "zephyr_fat": "zephyr-qemu-v3_7_fat_ram.service",
    "zephyr_lfs": "zephyr-qemu-v3_7_lfs.service",
    "zephyr_27_fat": "zephyr-qemu-v2_7_fat_ram.service",
    "zephyr_44_lfs": "zephyr-qemu-v4_4_lfs.service",
}

# A guest added to the matrix with no unit here would collect no row at all,
# and a removed one would leave a key that names nothing. Either is a silent
# change of what this test covers, so both fail at import.
if set(GUEST_UNITS) != set(TELNET_GUESTS):
    raise RuntimeError(
        f"GUEST_UNITS {sorted(GUEST_UNITS)} does not match the telnet guests "
        f"{sorted(TELNET_GUESTS)}. Add or remove the entry, with its unit from "
        "docs/contributing.md's Zephyr guest table."
    )

GUESTS = pytest.mark.parametrize(
    "backend", [pytest.param(b, id=embedded_param_id(b)) for b in TELNET_GUESTS]
)

_SSH_TIMEOUT = 60.0

# Run on the hop: print the cursor of the journal entry ``journalctl -n 1`` emits.
_PRINT_CURSOR = 'import sys, json; print("CURSOR=" + json.loads(sys.stdin.readline())["__CURSOR"])'


class HopJournal:
    """One guest's journal on its hop, over the lab tooling's password SSH."""

    def __init__(self, backend: str) -> None:
        target = _hop_ssh_target(backend)
        if target is None:
            pytest.fail(f"no hop credentials in lab data for {backend!r}", pytrace=False)
        self.ip, self.login, self.password = target
        self.unit = GUEST_UNITS[backend]

    def _ssh(self, remote: str) -> str:
        """Run *remote* on the hop and return its output; any failure fails the test.

        This blocks the event loop for up to ``_SSH_TIMEOUT``, and that is
        acceptable only because of when it runs: ``run_arm`` calls ``mark()``
        before its first cycle builds a host and ``since()`` after the final
        re-open has closed, so no console, keepalive or drain is waiting on the
        loop, and each guest's test is alone on its worker. It stays
        synchronous because it is the lab tooling's one password-SSH
        invocation, and threads beside the loop are not an option here. A call
        added between cycles would stall a live console and must not be made.
        """
        rc, out, err = _run_ssh(self.ip, self.login, self.password, remote, timeout=_SSH_TIMEOUT)
        if rc != 0:
            pytest.fail(
                f"hop {self.ip}: {remote[:80]!r} failed (rc={rc}): {err[-300:]}", pytrace=False
            )
        return out

    def mark(self) -> str:
        """The newest journal entry's cursor, after checking the guest's unit is active."""
        out = self._ssh(
            f"echo ACTIVE=$(systemctl is-active {self.unit}); "
            "journalctl -n 1 -o json --no-pager | "
            f"python3 -c {shlex.quote(_PRINT_CURSOR)}"
        )
        kv = dict(line.partition("=")[::2] for line in out.splitlines())
        if kv.get("ACTIVE") != "active":
            pytest.fail(
                f"{self.unit} is {kv.get('ACTIVE')!r} on the hop, not active: the guest is down "
                "or GUEST_UNITS no longer names its unit",
                pytrace=False,
            )
        if not kv.get("CURSOR"):
            pytest.fail(f"no journal cursor from the hop: {out[-300:]!r}", pytrace=False)
        return kv["CURSOR"]

    def since(self, position: str) -> list[JournalEntry]:
        """Every entry for the guest's unit after the cursor *position*."""
        after = shlex.quote(position)
        return parse_journal_json(
            self._ssh(f"journalctl -u {self.unit} --after-cursor {after} -o json --no-pager")
        )
