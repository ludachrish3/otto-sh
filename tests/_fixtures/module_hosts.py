"""The one definition of where the kernel-module suites run and what they build for.

Every suite that builds, loads or unloads a module asks :func:`module_hosts` for the lab it runs
in, the two hosts it drives, the kernel those hosts run, the machine architecture and the tree the
modules are built against. Nothing else spells them.

The answer is the same on every bed and for every view: the two guests of
``scripts/render_chaos_guest_seed.GUESTS`` (``ubumod1-qemu`` behind ``test1`` and ``ubumod2-qemu``
behind ``test2``), their lab, and the kernel release of the guest image. That kernel is not the
machine's own, so the build tree is the headers of that release, unpacked in the user's cache
(``scripts/bed/kernel_headers.py``): the one place a developer's machine and a runner both build
from. ``make module-guests`` starts the guests and unpacks the headers; :func:`require_guests` is
the check that it did. No module is loaded on ``test1`` to ``test4``.

The architecture is the machine's: a guest runs the architecture of the machine that hosts it.

``otto test`` runs as a child process whose environment is built from scratch; it computes the
definition itself, from the same guest table, and so decides exactly as its parent did.

:func:`require_kernel_release` is the check every suite makes before it loads anything: each
host's own ``uname -r`` must be the definition's release.
"""

import asyncio
import os
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MODULE_TEST_TIMEOUT_S = 600
"""The limit of a test that loads modules in the guests, as ``pytest.mark.timeout``: an upper
bound that turns a hang into an error. It is set for a guest without KVM, where the slowest module
test took 203 s (about 13 otto commands, each a login into an emulated guest). It bounds the test
itself, not its fixtures (`timeout_func_only`): a run that a fixture makes has its own limit."""

DEMO_MODULES = ("otto_kmod_demo2", "otto_kmod_demo", "otto_kmodcov")
"""The modules project5's suites load, in the order they are removed: both consumers, then the
library they depend on. A suite that loads any of them leaves none of them loaded."""


class KernelReleaseError(RuntimeError):
    """A host runs another kernel than the one the modules were built for."""


class CleanupError(RuntimeError):
    """A clean-up reached its last step and left something behind."""


@dataclass(frozen=True)
class ModuleHosts:
    """Where the module suites run and what they build for.

    ``ids`` are host ids of the lab ``lab``, in the order of the bed's hops. ``kernel_release`` is
    what ``uname -r`` prints on each of them and what the modules' vermagic names. ``arch`` is
    ``uname -m``. ``build_tree`` is the kernel tree the modules are built against. The hosts are
    the module guests, which exist for one run: a suite leaves nothing on them (not the staged
    files, not the counters).
    """

    lab: str
    ids: tuple[str, str]
    kernel_release: str
    arch: str
    build_tree: Path

    @property
    def pattern(self) -> "re.Pattern[str]":
        """A host-id pattern that matches exactly :attr:`ids`, for ``do_for_all_hosts``."""
        return re.compile("|".join(re.escape(i) for i in self.ids))

    @property
    def report_lab(self) -> str:
        """The lab selection ``otto cov report`` runs in: :attr:`lab`, joined with the unix lab.

        project5 declares a unit tier whose product lives on ``test3``, and a report in a lab
        without that product refuses the tier. Only ``test3``'s declaration is needed: a report of
        a run with no unit counts asks no host anything.
        """
        from tests._fixtures.bed_parts import UNIX_LAB

        return f"{self.lab}+{UNIX_LAB}"


def module_hosts() -> ModuleHosts:
    """Return the module hosts of this run: the guests, from the guest table.

    Every process computes the same answer, the ``otto test`` child included (it has the checkout
    on its library path), so nothing is handed down.
    """
    # Imported here, not at the top: a process that only reads the constants needs neither the
    # guest table nor the headers' helper.
    from scripts.bed import kernel_headers
    from scripts.render_chaos_guest_seed import module_guests

    first, second = module_guests()
    return ModuleHosts(
        lab=first.lab,
        ids=(first.host_id, second.host_id),
        kernel_release=first.kernel_release,
        arch=os.uname().machine,
        build_tree=kernel_headers.build_tree(),
    )


class GuestsNotReadyError(RuntimeError):
    """The module guests are not up, or their headers are not unpacked."""


def require_guests(hops: "Callable[[str], Any] | None" = None) -> None:
    """Refuse a run whose module guests are not up or whose build tree is not unpacked.

    THE check a module test or capture makes before it builds or loads anything. A guest is up
    when ``scripts/bed/ubuntu_ready.ready`` says so, the decision ``make module-guests`` waits
    for. *hops* maps a hop's host id to the way to run a command there (the bed's own ssh when
    None).

    Raises:
        GuestsNotReadyError: The build tree is missing, or a guest is not ready; the message
            says what to run.
    """
    from scripts.bed import ubuntu_ready
    from scripts.render_chaos_guest_seed import module_guests

    run = "run `make module-guests`"
    tree = module_hosts().build_tree
    if not tree.is_dir():
        raise GuestsNotReadyError(f"the kernel headers {tree} are not unpacked: {run}")
    way = hops if hops is not None else _bed_hops()
    for guest in module_guests():
        errors: list[str] = []
        if not ubuntu_ready.ready(way(guest.hop), guest, errors):
            why = f" ({'; '.join(errors)})" if errors else ""
            raise GuestsNotReadyError(
                f"the module guest {guest.host_id} behind {guest.hop} is not ready{why}: {run}"
            )


def bed_cell() -> "Any":
    """The bed's cell as ``make module-guests`` loads it: the checkout's lab file, no resources.

    The lease a test process holds (by its ancestor the lane) is the cell's record.
    """
    from scripts import bed_lease
    from scripts.lab_health import DEFAULT_HOSTS
    from tests._fixtures.paths import CHECKOUT_ROOT

    return bed_lease.load_cell(
        CHECKOUT_ROOT / DEFAULT_HOSTS, bed_lease.root_from(None), resources=False
    )


def _bed_hops() -> "Callable[[str], Any]":
    """The way to each hop of the module guests: the one ``make module-guests`` uses."""
    from scripts.bed import module_guests

    return module_guests.reach(bed_cell())


def check_kernel_releases(hosts: ModuleHosts, found: "Mapping[str, str]") -> None:
    """Refuse a host whose own kernel release is not the definition's.

    *found* maps a host id to what its ``uname -r`` printed. Every host of ``hosts.ids`` must be
    in it and must match; the first refusal names the host, both releases and what to do.

    Raises:
        KernelReleaseError: A host runs another release, or *found* has no answer for one.
    """
    for host_id in hosts.ids:
        release = found.get(host_id)
        if release is None:
            raise KernelReleaseError(
                f"nobody asked host {host_id} for its kernel release; the modules are built for "
                f"{hosts.kernel_release}. Ask every host of {', '.join(hosts.ids)} before loading."
            )
        if release.strip() != hosts.kernel_release:
            raise KernelReleaseError(
                f"host {host_id} runs kernel {release.strip()!r}, but the modules are built for "
                f"{hosts.kernel_release!r} and its kernel would refuse them. Nothing was loaded. "
                f"Bring {host_id} up on {hosts.kernel_release} (a guest takes it from the image "
                f"its table pins), or build for the release it runs."
            )


async def require_kernel_release(hosts: ModuleHosts, machines: "Iterable[Any]") -> None:
    """Ask every machine of *machines* for its ``uname -r`` and refuse a mismatch.

    THE check a suite makes before it loads or unloads anything. A *machine* is a host object
    with an ``id`` and an awaitable ``run``; the hosts are asked at once and each answer is
    judged by :func:`check_kernel_releases`.

    Raises:
        KernelReleaseError: A host runs another release.
        RuntimeError: A host could not be asked.
    """
    machines = list(machines)
    results = await asyncio.gather(*(m.run("uname -r") for m in machines))
    found: dict[str, str] = {}
    for machine, result in zip(machines, results, strict=True):
        if not result.is_ok:
            raise RuntimeError(f"could not ask host {machine.id} for its kernel release: {result}")
        found[machine.id] = result.only.output
    check_kernel_releases(hosts, found)


def loaded_modules(listing: str) -> set[str]:
    """The module names in the text of ``/proc/modules`` (the first word of each line)."""
    return {line.split(" ", 1)[0] for line in listing.splitlines() if line.strip()}


class Sweep:
    """A clean-up that must reach its last step, and then say everything that went wrong.

    THE clean-up rule of every suite that loads a module: :meth:`attempt` every removal even
    after one failed or one log could not be collected, then ask each host whether the modules are
    gone (:meth:`expect_unloaded`), and :meth:`finish` raises with all of it. A module that was
    already absent is fine; one still loaded, or a host that cannot be asked, is an error.

    The ``_async`` forms are the same steps for a suite that runs on the event loop.
    """

    def __init__(self) -> None:
        self.errors: list[str] = []

    def attempt(self, what: str, step: "Callable[[], object]") -> None:
        """Run *step*; a raise is recorded, never propagated."""
        try:
            step()
        except Exception as exc:  # noqa: BLE001 - the clean-up must reach its last step
            self.errors.append(f"{what}: {exc!r}")

    async def attempt_async(self, what: str, step: "Awaitable[object]") -> None:
        """Await *step*; a raise is recorded, never propagated."""
        try:
            await step
        except Exception as exc:  # noqa: BLE001 - the clean-up must reach its last step
            self.errors.append(f"{what}: {exc!r}")

    def _judge(self, host_id: str, modules: "Iterable[str]", loaded: "set[str]") -> None:
        self.errors.extend(
            f"{host_id}: module {name} is still loaded" for name in modules if name in loaded
        )

    def expect_unloaded(
        self, host_id: str, modules: "Iterable[str]", listing: "Callable[[], str]"
    ) -> None:
        """Ask *host_id* (*listing* returns its ``/proc/modules``) and record each module left."""
        try:
            loaded = loaded_modules(listing())
        except Exception as exc:  # noqa: BLE001 - a host that cannot be asked is an error
            self.errors.append(f"{host_id}: could not be asked what is loaded: {exc!r}")
            return
        self._judge(host_id, modules, loaded)

    async def expect_unloaded_async(
        self, host_id: str, modules: "Iterable[str]", listing: "Callable[[], Awaitable[str]]"
    ) -> None:
        """:meth:`expect_unloaded` for a *listing* that is awaited."""
        try:
            loaded = loaded_modules(await listing())
        except Exception as exc:  # noqa: BLE001 - a host that cannot be asked is an error
            self.errors.append(f"{host_id}: could not be asked what is loaded: {exc!r}")
            return
        self._judge(host_id, modules, loaded)

    def finish(self) -> None:
        """Raise every recorded error at once.

        Raises:
            CleanupError: Something was left behind or could not be removed or asked.
        """
        if self.errors:
            raise CleanupError("the clean-up left state behind:\n" + "\n".join(self.errors))


def main(argv: "list[str] | None" = None) -> int:
    """Print one fact of this run's definition for a script: ``lab``, the lab the hosts are in.

    The Makefile asks for the lab (``MODULES_LAB``) so that the lane's lease names the lab its
    tests will use, from the one definition and never from a spelling of its own.
    """
    import sys

    words = list(sys.argv[1:] if argv is None else argv)
    if words != ["lab"]:
        sys.stderr.write("usage: python -m tests._fixtures.module_hosts lab\n")
        return 2
    sys.stdout.write(module_hosts().lab + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
