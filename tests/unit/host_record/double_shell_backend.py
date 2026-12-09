"""The shell backend's double: the one name ``otto.host.transfer.shell`` holds that varies.

``staged_temp_name`` (``otto.host.transfer.shell``) names a put's temporary file and a get's
local one ``<dest>.otto-<uuid4().hex[:8]>``. The facade on that module's ``uuid`` answers
``uuid4()`` with a count, so a record does not change from run to run. Any other name of
``uuid`` is a fault.

The count starts at 1 for each call's double. Names cannot collide across calls: each call
runs on a fresh world and a fresh local directory, and within one call the count only
grows. Even a temporary another call left would not matter: a put's first chunk opens its
temp with ``>``, which truncates, and the product removes a failed temp
(``_cleanup_temp``, ``rm -f``).
"""

from typing import Any

from ._install import Patch
from ._ledger import Ledger
from ._record import Recorder
from ._world import World


class _Token:
    def __init__(self, number: int) -> None:
        self.hex = f"{number:08x}" + "0" * 24


class _UuidFacade:
    def __init__(self, ledger: Ledger) -> None:
        self._ledger = ledger
        self._count = 0

    def uuid4(self, *args: Any, **kwargs: Any) -> _Token:
        """A staged temp's token: counted per call."""
        with self._ledger.guarded("shell backend uuid4"):
            if args or kwargs:
                raise self._ledger.fault("shell backend", f"uuid4{args!r} {kwargs!r}")
            self._count += 1
            return _Token(self._count)

    def __getattr__(self, name: str) -> Any:
        raise self._ledger.fault("shell backend", f"uuid.{name} is not modelled")


def patches(world: World, recorder: Recorder, ledger: Ledger) -> list[Patch]:
    """Replace the ``uuid`` the shell backend's module holds."""
    from otto.host.transfer import shell

    return [Patch(shell, "uuid", _UuidFacade(ledger))]
