"""Positive typing fixture: ``all_remote_hosts()`` yields ``RemoteHost`` in every spelling."""

from collections.abc import Iterator

from typing_extensions import assert_type

import otto
from otto import OttoContext, ProjectActions
from otto.host.remote_host import RemoteHost


def module_walk() -> None:
    assert_type(otto.all_remote_hosts(), Iterator[RemoteHost])
    for host in otto.all_remote_hosts(filter=lambda h: h.ip.startswith("10.")):
        _ = host.ip


def context_walk(ctx: OttoContext) -> None:
    assert_type(ctx.all_remote_hosts(), Iterator[RemoteHost])


class Actions(ProjectActions):
    def body(self) -> None:
        for host in self.ctx.all_remote_hosts():
            assert_type(host, RemoteHost)
