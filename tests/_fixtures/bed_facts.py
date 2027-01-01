"""What the bed of this run says about itself, for the locks that depend on it.

A bed that a runner brings up writes a bed file (``scripts/bed/bed_file.py``), which
``OTTO_BED_FILE`` names. The local bed has none: there the locks are those of a shared bed.
"""

from __future__ import annotations

import functools
from pathlib import Path

from scripts.bed.bed_file import BedFile, read
from tests._ambient_env import ambient

BED_FILE_ENV = "OTTO_BED_FILE"

LOCAL_BED = BedFile(own_bed=False, guests_share_cpu=True)
"""The bed without a bed file: other runs may use it, and its guests are emulated."""


@functools.cache
def bed_facts() -> BedFile:
    """The bed file ``OTTO_BED_FILE`` names, read once, or :data:`LOCAL_BED` where none is named.

    A named file that cannot be read raises (``OSError`` or ``ValueError``).
    """
    path = ambient(BED_FILE_ENV, "")
    return read(Path(path)) if path else LOCAL_BED
