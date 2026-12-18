"""Where every bed lock lives: one directory for every session of this user.

A host lease (``_host_pool``) or a console lock (``_console_lock``) only
excludes another holder that opens the same file. The directory used to be
``tmp_path_factory.getbasetemp().parent``, which pytest makes per session
under xdist (a worker's basetemp is ``<session>/<gw>``), per user under
``-n0`` and anything under ``--basetemp``: two sessions on one lab host locked
two files. This root depends on none of that. It is a fixed ``/tmp`` path,
never ``TMPDIR``, so a session whose temp dir differs still meets the others
here, the way ``/tmp/otto-gs.lock`` does for the docs captures.
``BED_LOCK_ROOT`` moves it, for tests that must not touch the real locks.

How long a test may queue for a bed host (:func:`bed_lock_wait`) is decided
here too. ``BED_LOCK_WAIT`` sets it. It is not ``BED_LEASE_WAIT``
(``scripts/bed_lease.py``), which is how long a whole lane waits for the bed.
"""

import getpass
import os
from pathlib import Path

from otto.utils import env_seconds

BED_LOCK_ROOT_ENV = "BED_LOCK_ROOT"

BED_LOCK_WAIT_ENV = "BED_LOCK_WAIT"

DEFAULT_BED_LOCK_WAIT = 1200.0
"""Seconds a test may queue for a bed host before it fails, naming the holder.

The queue is off the per-test clock (``_host_pool.lease_unix_host``), so this
is its only bound, and it sits well inside a lane's 2400 s cap. A stuck holder
then fails the test with a message instead of stalling the lane until that
cap kills it.
"""


def bed_lock_root() -> Path:
    """Return the bed-lock directory, made on first use."""
    # A literal /tmp, not tempfile.gettempdir(): every session of this user meets here.
    default = f"/tmp/otto-bed-locks-{getpass.getuser()}"
    root = Path(os.environ.get(BED_LOCK_ROOT_ENV) or default)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def lock_dir_or_root(lock_dir: Path | None) -> Path:
    """Return ``lock_dir`` when a test of the lock injects one, else :func:`bed_lock_root`."""
    return bed_lock_root() if lock_dir is None else lock_dir


def bed_lock_wait() -> float:
    """Return how many seconds a test may queue for a bed host: ``BED_LOCK_WAIT``, else 1200.

    Read by :func:`otto.utils.env_seconds`: the value must be a finite number
    of seconds greater than 0, else :class:`~otto.errors.OttoError` names the
    variable. The queue is off the per-test clock, so an infinite or NaN bound
    would let a worker wait forever.
    """
    seconds = env_seconds(BED_LOCK_WAIT_ENV)
    return DEFAULT_BED_LOCK_WAIT if seconds is None else seconds
