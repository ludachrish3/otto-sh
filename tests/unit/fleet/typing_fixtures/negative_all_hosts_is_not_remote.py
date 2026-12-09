"""Negative typing fixture: ``all_hosts()`` still yields ``Host``, so a RemoteHost-only read fails.

The existing walk keeps its type (#1869 is additive): its hosts are narrowed
with ``isinstance`` before a ``RemoteHost``-only attribute is read.
"""

import otto


def module_walk() -> None:
    for host in otto.all_hosts():
        _ = host.ip  # ty: ignore[missing-attribute]
