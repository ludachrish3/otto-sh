"""The one place otto imports asyncssh.

``import asyncssh`` looks for two optional native libraries while it loads:
liboqs (the sntrup761 key exchange) and nettle (the UMAC message
authentication codes). It asks ``ctypes.util.find_library``, which on glibc
Linux has three legs: the dynamic linker's cache (``ldconfig -p``), then
``gcc``, then ``ld``. The last two start a compiler and a linker to answer a
name the cache does not list. A machine without liboqs paid that on every
command that reached SSH: eight extra processes and about a thousand file
operations, before the connection opened.

This module imports asyncssh with the lookup held to the first leg. Every other
module takes the name from here::

    from ._asyncssh import asyncssh

A function that needs asyncssh writes that line in its own body, as it wrote
``import asyncssh`` before: the import stays as late as it was. A name used only
in annotations is still imported from ``asyncssh`` itself under
``if TYPE_CHECKING:``, which loads nothing.

**What this gives up.** A liboqs or nettle the linker cache does not list is
not found, even where ``gcc`` or ``ld`` would have found it: a library
installed without running ``ldconfig``, or one reachable only through
``LIBRARY_PATH`` or ``LD_LIBRARY_PATH``. On a system whose C library has no
``ldconfig -p`` (musl), the cache finds neither library. nettle has one place
of its own that this module leaves alone: asyncssh first loads
``libnettle.so.9`` or ``libnettle.so.8`` by absolute path from the ``lib``
directory of ``sys.prefix`` and then ``sys.base_prefix`` (``/usr/lib`` for a
system Python, where musl distributions install it), and asks
``find_library`` only when neither loads. That starts no process. A library
found nowhere leaves asyncssh with no sntrup761 key exchange or no UMAC, and it
negotiates the algorithms it still has.
:doc:`/architecture/ssh-algorithms` states this for users.

The lookup is held for the whole of asyncssh's import, so a library one of its
own dependencies looks up in that time is answered from the cache as well.

asyncssh imported by other code before otto reaches this module has already run
its own lookup; this import then finds it loaded and changes nothing.

**The deprecations asyncssh raises on its own.** cryptography deprecates
algorithms asyncssh still names, and asyncssh raises the warnings from its own
modules, some of them while it imports. Being the one import site, this module
installs the filters that silence exactly those
(:func:`install_asyncssh_warning_filters`) before it imports asyncssh.
"""

import contextlib
import ctypes.util
import warnings
from collections.abc import Generator
from typing import Any, cast

__all__ = ["asyncssh"]


FFDH_DEPRECATION_MESSAGE = r"Diffie-Hellman over finite fields \(FFDH\) is deprecated"
"""Regex for cryptography 50's finite-field Diffie-Hellman deprecation, as a prefix.

asyncssh routes every ``diffie-hellman-group*`` key exchange through it
(``asyncssh/crypto/dh.py``), so the warning fires twice per handshake
exactly when the peer is a legacy sshd that speaks nothing else. otto can do
nothing about the peer's algorithm set; the removal the message announces is
guarded by ``tests/unit/host/test_legacy_ssh_algorithms.py`` instead.
"""

FFDH_DEPRECATION_MODULE = r"asyncssh\.crypto\.dh"
"""The module the FFDH warning is attributed to. The filter is scoped to it on
purpose: the same deprecation reached from anywhere else still surfaces."""

DSA_DEPRECATION_MESSAGE = r"DSA is deprecated"
"""Regex for cryptography 51's DSA deprecation, as a prefix.

asyncssh names cryptography's DSA classes at module level in
``asyncssh/crypto/misc.py`` and ``asyncssh/crypto/dsa.py``, so every
``import asyncssh`` raises it five times under cryptography 51, whether or not
anything ever uses a DSA key (#1654). No asyncssh release avoids it yet.
"""

DSA_DEPRECATION_MODULE = r"asyncssh\.crypto\.(misc|dsa)"
"""The two modules the DSA warning is attributed to. Scoped the same way as
:data:`FFDH_DEPRECATION_MODULE`: a DSA deprecation from anywhere else surfaces."""

_SILENCED: tuple[tuple[str, str], ...] = (
    (FFDH_DEPRECATION_MESSAGE, FFDH_DEPRECATION_MODULE),
    (DSA_DEPRECATION_MESSAGE, DSA_DEPRECATION_MODULE),
)
"""Every cryptography deprecation otto silences, as ``(message, module)`` regexes.

Both come from asyncssh's own code and neither is anything a user can act on.
"""


def install_asyncssh_warning_filters() -> None:
    """Silence the cryptography deprecations asyncssh raises on its own (:data:`_SILENCED`).

    Runs before this module imports asyncssh (the DSA warning fires during the
    import) and again on every connect (the FFDH one fires during a handshake).

    Idempotent by content and position rather than by a module flag:
    ``warnings.filters`` is process state that tests reset with
    ``catch_warnings`` (a flag would then report "installed" for a list that
    no longer holds the entries), and anyone can push an ``error`` entry in
    front of installed copies afterwards — pytest does exactly that per test
    — which shadows them. So each entry is kept exactly once, at the front.
    """
    from cryptography.utils import CryptographyDeprecationWarning

    def is_ours(entry: Any, message_pattern: str, module_pattern: str) -> bool:
        action, message, category, module, _lineno = entry
        return (
            action == "ignore"
            and message is not None
            and message.pattern == message_pattern
            and category is CryptographyDeprecationWarning
            and module is not None
            and module.pattern == module_pattern
        )

    count = len(_SILENCED)
    head = list(warnings.filters[:count])
    if len(head) == count and all(
        is_ours(entry, message, module)
        for entry, (message, module) in zip(head, _SILENCED, strict=True)
    ):
        return
    for message, module in reversed(_SILENCED):
        warnings.filterwarnings(
            "ignore", message=message, category=CryptographyDeprecationWarning, module=module
        )
    # typeshed declares warnings.filters as a read-only Sequence; at runtime it
    # is the live list the C module reads, and the slice keeps the entries just
    # inserted at the front while dropping every stale copy behind them.
    filter_list = cast("list[Any]", warnings.filters)
    # This slice assignment mutates warnings.filters IN PLACE without calling
    # warnings._filters_mutated(): harmless here because every entry the
    # comprehension removes duplicates one already at the front, so no
    # filter's match outcome changes either way. Assumes warnings.filters is
    # the live list this venv's C module reads (true on 3.10 and on GIL builds
    # of 3.14); a free-threaded 3.14 with context-aware warnings reads the
    # active context's list instead, not this module attribute.
    filter_list[count:] = [
        entry
        for entry in filter_list[count:]
        if not any(is_ours(entry, message, module) for message, module in _SILENCED)
    ]


@contextlib.contextmanager
def _linker_cache_lookup() -> Generator[None, None, None]:
    """Hold ``ctypes.util.find_library`` to the dynamic linker's cache.

    The cache leg is the stdlib's own function, so what it finds and how it
    reads ``ldconfig`` stay the stdlib's. Only the glibc branch of
    ``ctypes.util`` defines it. Where it is absent (a libc other than glibc, or a
    CPython that renamed it) the lookup is left as the platform has it; on
    Linux the SSH surfaces of the import budget would then show the compiler
    runs coming back.
    """
    cache_leg = getattr(ctypes.util, "_findSoname_ldconfig", None)
    if cache_leg is None:
        yield
        return
    platform_lookup = ctypes.util.find_library
    ctypes.util.find_library = cache_leg
    try:
        yield
    finally:
        ctypes.util.find_library = platform_lookup


install_asyncssh_warning_filters()
with _linker_cache_lookup():
    import asyncssh
