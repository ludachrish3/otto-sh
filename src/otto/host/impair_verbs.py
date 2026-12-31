"""The verbs that impair a host's own interfaces, for every host class that has them.

They read their options here and leave the work to the link code, which
:func:`~otto.link.host_slot.host_form` imports when a verb first runs.
"""

import contextlib
from typing import TYPE_CHECKING

from ..link.host_slot import HostImpairments, HostImpairReport, HostRepairReport, host_form
from ..link.options import (
    Corrupt,
    Delay,
    Direction,
    Duplicate,
    Expire,
    ImpairInterface,
    ImpairPort,
    Interface,
    Jitter,
    Loss,
    Proto,
    Rate,
    Reorder,
    RepairPort,
    Side,
    impair_request,
    repair_selector,
)
from ..utils import _prints_errors_unfolded, cli_exposed

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


class ImpairVerbs:
    """Mixin: ``impairments``, ``impair``, ``impaired`` and ``repair``."""

    __slots__ = ()

    @cli_exposed(
        output_dir=False,
        dry_run_preview=True,
        help_="List otto's impairments on this host's interfaces, whoever placed them.",
    )
    async def impairments(self, *, interface: Interface = None) -> HostImpairments:
        """List everything of otto's on this host's interfaces, whoever placed it.

        That is each impairment on what an interface sends or receives, with
        its parameters, and what an interrupted change left. otto knows its own
        by the marks it puts on them, so no lab and no link is needed. It is a
        read: nothing changes on the host, and no command needs sudo, except for
        a container, whose network only root can enter. A dry run reads nothing.

        A read that fails does not hide the others: the report's ``unread`` says
        what is missing. Only a host that can say nothing at all is an error.

        Args:
            interface: Report only this interface, or this device of otto's.
                Whether the host has it is not checked.

        Raises:
            ~otto.link.ImpairmentRefusedError: this host is not marked
                ``netem_capable``, or its impairer cannot find what it placed.
            ~otto.link.LinkHostUnreachableError: the host could neither list
                what its interfaces send nor otto's own devices, and gave no
                answer to the first of the two.
            ~otto.link.LinkCommandFailedError: the same, but the first of the two
                failed with an answer.
        """
        return await host_form().impairments(self, interface=interface)

    @_prints_errors_unfolded
    @cli_exposed(
        output_dir=False,
        dry_run_preview=True,
        help_="Impair what one interface of this host sends, receives, or both.",
    )
    async def impair(  # noqa: PLR0913 — one parameter per option
        self,
        *,
        delay: Delay = None,
        jitter: Jitter = None,
        loss: Loss = None,
        rate: Rate = None,
        corrupt: Corrupt = None,
        duplicate: Duplicate = None,
        reorder: Reorder = None,
        expire: Expire = None,
        port: ImpairPort = None,
        proto: Proto = None,
        side: Side = None,
        interface: ImpairInterface = None,
        direction: Direction = None,
    ) -> HostImpairReport:
        """Impair one interface of this host: what it sends, what it receives, or both.

        The impairments given are laid over what otto has there already, and a
        zero clears that one. Traffic otto needs to reach this host, and the hosts
        behind it, is kept unimpaired, but nothing of a container's is. Every way
        is changed and read back, or the interface is put back as it was, and a
        warning names what could not be. A dry run sends no command and reports what
        it would do.

        Without *interface* it is the one this host declares. When it declares
        none, it is the one otto logs in through. A container has to be in only
        one docker network then. Only one otto may change an
        interface at a time. Tasks of one program wait for each other.

        Args:
            delay: Delay in milliseconds, or text with a ``us``/``ms``/``s`` suffix.
            jitter: Jitter, spelled as *delay*. It needs a delay.
            loss: Packet loss in percent.
            rate: Rate limit with a tc unit, such as ``"10mbit"``.
            corrupt: Corruption in percent.
            duplicate: Duplication in percent.
            reorder: Reordering in percent. It needs a delay.
            expire: Seconds after which the impairment clears itself. A container
                refuses it, for now: impair it inside :meth:`impaired` instead, or clear it
                with :meth:`repair`.
            port: One port or a ``START:END`` range to scope the impairment to.
            proto: With *port*, ``"tcp"`` or ``"udp"``.
            side: With *port*, ``"dst"`` or ``"src"``.
            interface: The interface to impair. For a container the name of a docker
                network works too.
            direction: ``"out"`` for only what it sends, ``"in"`` for only what
                it receives; both by default. It can be a
                :class:`~otto.link.Way` too: it is the ``way`` of the report's
                entries.

        Raises:
            ~otto.errors.InvalidOptionError: an option cannot be read, or no
                impairment was given.
            ~otto.link.ImpairmentRefusedError: otto declines, for instance
                because this host is not marked ``netem_capable``, because
                somebody else shapes the interface, because its own session
                could not be kept, or because *expire* was given to a host that
                takes none.
            ~otto.link.LinkCommandFailedError: a command failed, or the
                interface did not take the impairment. Or the message says that
                the interface was impaired and only the clean-up of an older
                timer failed. Then the impairment stands, and :meth:`repair`
                removes it.
            ~otto.link.LinkHostUnreachableError: this host did not answer.
            ~otto.host.errors.UnsupportedOnUserlandError: *expire* was given,
                and this host has no ``bash`` to run the timer.
        """
        request = impair_request(
            delay=delay,
            jitter=jitter,
            loss=loss,
            rate=rate,
            corrupt=corrupt,
            duplicate=duplicate,
            reorder=reorder,
            expire=expire,
            port=port,
            proto=proto,
            side=side,
        )
        return await host_form().impair(
            self, request=request, interface=interface, direction=direction
        )

    @contextlib.asynccontextmanager
    async def impaired(  # noqa: PLR0913 — one parameter per option
        self,
        *,
        delay: Delay = None,
        jitter: Jitter = None,
        loss: Loss = None,
        rate: Rate = None,
        corrupt: Corrupt = None,
        duplicate: Duplicate = None,
        reorder: Reorder = None,
        expire: Expire = None,
        port: ImpairPort = None,
        proto: Proto = None,
        side: Side = None,
        interface: ImpairInterface = None,
        direction: Direction = None,
    ) -> "AsyncGenerator[HostImpairReport, None]":
        """Impair one interface while the body of an ``async with`` runs, then put back what it had.

        It takes what :meth:`impair` takes, impairs what that would, and yields its
        report. When the body ends, also by an exception or a cancellation, the
        interface gets back what it had before, as ``tc`` showed it. That is
        nothing, or an earlier impairment. An expire timer that was to clear that
        one is started again, to end at about the same time. If that time came
        inside the body, the earlier impairment does not come back. A dry run
        yields the plan, and the body runs with nothing impaired.

        With *port* that is about the one port or range. Blocks nest. One
        inside another for the same port ends the outer one's timer while it
        runs, so it needs an *expire* of its own. Blocks for different ports can
        end in any order. Only one otto may change an interface at a time.
        Tasks of one program wait for each other, but not for the body of a block.

        If otto is killed inside the block, only *expire* clears the impairment,
        and it clears an earlier one with it.

        This does not call :meth:`impair`. A class that overrides that one to do
        something more overrides both.

        Args:
            delay: As :meth:`impair` takes it, like everything else here.
            jitter: Jitter. It needs a delay.
            loss: Packet loss in percent.
            rate: Rate limit with a tc unit.
            corrupt: Corruption in percent.
            duplicate: Duplication in percent.
            reorder: Reordering in percent. It needs a delay.
            expire: Seconds after which the impairment clears itself, also inside the
                block. Then the block still puts back what was there. A host that takes
                no expiry, a container for now, refuses it as :meth:`impair` does.
            port: One port or a ``START:END`` range to scope the impairment to.
            proto: With *port*, ``"tcp"`` or ``"udp"``.
            side: With *port*, ``"dst"`` or ``"src"``.
            interface: The interface to impair.
            direction: ``"out"`` or ``"in"``; both by default.

        Raises:
            ~otto.link.ImpairmentRefusedError: otto declines, as :meth:`impair`
                does, or because it could not put back what is there: an expire
                timer, or an option that otto cannot write. Like every other error
                of :meth:`impair`, it is raised before the body runs.
            ~otto.link.ImpairmentRestoreError: the body returned, and not
                everything is as it was: somebody else changed the
                impairment inside the block, or it could not be put back. A body
                that raised keeps its exception, and a warning says so. A
                cancellation that comes while the impairment is put back takes the
                place of either.
        """
        request = impair_request(
            delay=delay,
            jitter=jitter,
            loss=loss,
            rate=rate,
            corrupt=corrupt,
            duplicate=duplicate,
            reorder=reorder,
            expire=expire,
            port=port,
            proto=proto,
            side=side,
        )
        async with host_form().impaired(
            self, request=request, interface=interface, direction=direction
        ) as report:
            yield report

    @_prints_errors_unfolded
    @cli_exposed(
        output_dir=False,
        dry_run_preview=True,
        help_="Clear otto's impairments on this host's interfaces, whoever placed them.",
    )
    async def repair(
        self,
        *,
        interface: Interface = None,
        direction: Direction = None,
        port: RepairPort = None,
        proto: Proto = None,
        side: Side = None,
    ) -> HostRepairReport:
        """Clear what otto has on this host's interfaces, whoever placed it.

        That is each impairment with otto's mark, its expire timer, and what an
        interrupted change left. What somebody else placed stays as it is. Only one
        otto may change an interface at a time. A dry run sends no command and
        reports what it would do.

        One interface that fails does not stop the others.

        Args:
            interface: Repair only this interface. The lab need not declare it.
            direction: ``"out"`` for only what it sends, ``"in"`` for only what
                it receives; both by default. It can be a
                :class:`~otto.link.Way` too: it is the ``way`` of the report's
                records.
            port: Repair only the impairment of this port or ``START:END`` range.
            proto: With *port*, ``"tcp"`` or ``"udp"``, as it was impaired.
            side: With *port*, ``"dst"`` or ``"src"``, as it was impaired.

        Raises:
            ~otto.errors.InvalidOptionError: an option cannot be read.
            ~otto.link.ImpairmentRefusedError: otto declines, for instance
                because this host is not marked ``netem_capable`` or somebody
                else shapes *interface*, and there was nothing else to do.
            ~otto.link.LinkCommandFailedError: this host has no such
                *interface*, or a command failed, and there was nothing else to do.
            ~otto.link.LinkHostUnreachableError: this host did not answer.
            ~otto.link.HostRepairError: something failed beside what was done.
                Its ``report`` has both.
        """
        selector = repair_selector(port=port, proto=proto, side=side)
        return await host_form().repair(
            self, interface=interface, direction=direction, selector=selector
        )
