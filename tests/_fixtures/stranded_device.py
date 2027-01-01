"""A modelled device whose session stays another user's after a transfer made as them.

For the unit tests of the contracts that move files. Every other answer is the device's own:
the transfer does what it should, an ``as_user()`` block with no transfer in it gives the
login back, and the fixture's elevated commands answer as ever, as they do on a cell whose
files are placed through a host of their own. Only a plain call on the judged host shows it.
"""

import contextlib
from typing import Any

from otto.result import CommandResult, Results
from otto.utils import Status
from tests.conformance._options import AS_USER_ROAD, USER_ROAD
from tests.conformance._transferred import succeeded
from tests.conformance._vocabulary import POSIX


def stranded_by(
    model: "type[Any]", road: str, verb: str, *, user: "str | None" = None
) -> "type[Any]":
    """*model*, a modelled device, whose first *verb* down *road* (``user=``, or inside
    ``as_user()``), made or refused, leaves its session that user's until it is closed: any
    user's, or *user*'s alone. Down :data:`OWN_ROAD`, a call that names nobody, it is the first
    that fails, and the session is :data:`STRANGER`'s."""
    only = user

    class Stranded(model):
        stays: "str | None" = None
        scope_user: "str | None" = None
        carried = False
        closes = 0

        async def _made(self, made: str, user: "str | None", args: Any, kwargs: Any) -> Any:
            got: Any = None
            try:
                got = await getattr(super(), made)(*args, user=user, **kwargs)
                return got
            finally:
                if made == verb and self.closes == 0:
                    named = user or self.scope_user
                    if road == USER_ROAD and user is not None and only in (None, user):
                        self.stays = user
                    if road == OWN_ROAD and named is None and not succeeded(got):
                        self.stays = STRANGER
                    self.carried = self.scope_user is not None and only in (None, self.scope_user)

        async def put(self, *args: Any, user: "str | None" = None, **kwargs: Any) -> Any:
            return await self._made("put", user, args, kwargs)

        async def get(self, *args: Any, user: "str | None" = None, **kwargs: Any) -> Any:
            return await self._made("get", user, args, kwargs)

        @contextlib.asynccontextmanager
        async def as_user(self, *, user: str):
            self.carried = False
            async with super().as_user(user=user) as entered:
                self.scope_user = user
                try:
                    yield entered
                finally:
                    self.scope_user = None
            if road == AS_USER_ROAD and self.carried:
                self.stays = user

        async def run(self, command: str, **kwargs: Any) -> Any:
            if self.stays is None or kwargs.get("sudo"):
                return await super().run(command, **kwargs)
            assert command == POSIX.whoami_command, f"a plain command: {command!r}"
            answer = CommandResult(
                status=Status.Success, output=self.stays, command=command, retcode=0
            )
            return Results.collect(items=[answer])

        async def close(self) -> None:
            self.stays = None
            self.closes += 1

    return Stranded


OWN_ROAD, STRANGER = "own", "modelled-stranger"
"""The road of a call that names nobody, and whose a failed one leaves the session."""

ROADS = (USER_ROAD, AS_USER_ROAD)
"""The roads a transfer names another user by."""
