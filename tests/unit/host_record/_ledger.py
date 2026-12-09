"""Faults in the harness, kept per call.

A double or a recogniser asked for something it does not model raises a
:class:`HarnessFault`, and records it in the call's :class:`Ledger` first:
otto catches some exceptions and returns them as failed results, so the
ledger, not the exception, is what decides that a call faulted.
"""

import contextlib
from collections.abc import Iterator
from dataclasses import dataclass, field


class HarnessFault(Exception):  # noqa: N818 -- the name every track uses
    """The harness was asked for something it does not model."""


@dataclass
class Ledger:
    """The faults of one call, in the order they happened."""

    faults: list[str] = field(default_factory=list)

    def fault(self, where: str, detail: str) -> HarnessFault:
        """Record a fault at *where* and return the exception to raise."""
        text = f"{where}: {detail}"
        self.faults.append(text)
        return HarnessFault(text)

    @contextlib.contextmanager
    def guarded(self, where: str, answers: tuple[type[BaseException], ...] = ()) -> Iterator[None]:
        """Turn anything but a fault or one of *answers* raised inside into a recorded fault.

        *answers* are what the world's facts call for (a login refused); any
        other exception is the double's own failure, and otto must not get
        to treat it as the world's answer.
        """
        try:
            yield
        except HarnessFault:
            raise
        except answers:
            raise
        except Exception as exc:
            raise self.fault(where, f"{type(exc).__name__}: {exc}") from exc
