"""The one way this tree reaches a host's transfer backend OBJECT.

Three surfaces need the backend itself rather than the transfer NAME --
``transfer-mode`` asks it whether it carries a mode, ``transfer-progress`` asks
it what it promises the progress bar, and the suite's own filesystem use asks it to
mount a Zephyr disk (:func:`tests.conformance._halves.ensure_mounted`) -- and all
must reach it the same way, through the same refusal, or the next one to be written
quietly invents another answer to "this host has no readable backend".

NOT :mod:`tests.conformance._controls`. That module is about POSITIVE CONTROLS
-- proving an instrument can go red -- and this is not one: it is an accessor
both a contract and a control call.
"""

from otto.host.host import BaseHost
from otto.host.transfer import BaseFileTransfer
from otto.host.transfer.registry import TRANSFER_BACKENDS, connection_protocol
from tests._fixtures.profiles import Cell


def transfer_backend_of(
    host: BaseHost, cell: "Cell | str", *, refusal_tail: str
) -> BaseFileTransfer:
    """*host*'s transfer backend, or a loud failure naming *cell* and *refusal_tail*.

    *cell* is the cell, or the host's name where the caller holds no cell.

    Reached through the private attribute the host families happen to agree
    on (:class:`~otto.host.local_host.LocalHost`,
    :class:`~otto.host.unix_host.UnixHost` and
    :class:`~otto.host.embedded_host.EmbeddedHost` each name it ``_file_transfer``),
    because there is no public one: the registry (``build_transfer_backend``)
    would build one for ``sftp`` and ``scp`` but refuses the ``local`` cell,
    whose transfer name deliberately records the ABSENCE of a registered
    backend rather than naming one.

    Deliberately not ``getattr(host, "_file_transfer", None)`` with a lenient
    default. A host this cannot read is a cell whose contract has never been
    measured, and the honest report of that is a named failure, not a quietly
    skipped assertion.

    *refusal_tail* is the CALLER'S half of that failure and is required, with
    no default: the two surfaces ask this backend different questions, and a
    refusal that named neither would tell a reader which host failed but not
    what it was being asked. It completes the sentence
    ``"<cell>: <HostType> exposes no `_file_transfer`, so ..."``.
    """
    backend = getattr(host, "_file_transfer", None)
    if backend is None:
        raise AssertionError(
            f"{cell}: {type(host).__name__} exposes no `_file_transfer`, so {refusal_tail}"
        )
    return backend


def opens_its_own_ssh(transfer: str) -> bool:
    """Whether the backend named *transfer* carries its bytes over the host's ssh connection,
    authenticated as its ssh credential, rather than through the session's commands.

    Read from the product's own declaration
    (:func:`otto.host.transfer.registry.connection_protocol`), never restated here.
    """
    return connection_protocol(transfer) == "ssh"


def opens_its_own_connection(transfer: str) -> bool:
    """Whether the backend named *transfer* moves its bytes over a connection it opens itself,
    as whom that connection signs in, so the user of the session's commands does not reach
    it: an ssh one (:func:`opens_its_own_ssh`) or one it signs in on
    (:func:`signs_in_for_itself`)."""
    return opens_its_own_ssh(transfer) or signs_in_for_itself(transfer)


def signs_in_for_itself(transfer: str) -> bool:
    """Whether the backend named *transfer* logs in with a credential of its own, so a cred
    may be scoped to it and ``user=`` over it is a separate sign-in.

    Read from the product's own registration (``TransferMetadata.authenticates``, the
    declaration ``otto.host.capability.authenticating_protocols`` reads), never restated here;
    ``False`` for a name no backend is registered under.
    """
    entry = TRANSFER_BACKENDS.find(name=transfer)
    return entry is not None and entry.metadata.authenticates
