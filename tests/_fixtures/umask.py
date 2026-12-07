"""Run a block under a known umask, and give the process's own back after it."""

import contextlib
import os
from collections.abc import Iterator


@contextlib.contextmanager
def umask(mask: int) -> Iterator[None]:
    """Set the process umask to *mask* for the block; restore the previous one after."""
    previous = os.umask(mask)
    try:
        yield
    finally:
        os.umask(previous)
