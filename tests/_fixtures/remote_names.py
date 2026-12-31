"""The names tests give files on a host that other xdist workers use too."""


def remote_name(worker_id: str, basename: str) -> str:
    """Namespace a remote transfer filename by the running xdist worker.

    The host-contract and stability tests transfer to fixed names under a
    shared remote dir, and ``ssh``+``telnet`` share one host (``test1:/tmp``)
    while ``local`` shares the runner's ``/tmp``. Under ``-n auto`` — and the
    ``COUNT`` soak repeats — different workers would otherwise race the same
    remote path, one worker's delete/overwrite corrupting another's get
    (surfacing as ``scp: No such file`` or ``content corrupt``). Tests run
    sequentially within a worker, so the worker id is a sufficient key. Under
    a non-xdist run ``worker_id`` is ``"master"``, which is equally fine.
    """
    return f"{worker_id}_{basename}"
