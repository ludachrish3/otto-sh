"""The one definition of where the kernel-module suites run and what they build for.

Every suite that builds, loads or unloads a module asks :func:`module_hosts` for the lab it runs
in, the two hosts it drives, the kernel those hosts run, the machine architecture and the tree the
modules are built against. Nothing else spells them.

Two beds answer it:

- A bed whose view names the module guests' lab (``BED_LABS=modules``, as a runner's lane has it)
  runs the modules on the two guests of ``scripts/render_chaos_guest_seed.GUESTS``: their host
  ids, their lab and the kernel release of the guest image. That kernel is not the machine's own,
  so the build tree is the headers package of that release, ``/usr/src/linux-headers-<release>``.
- Any other view (unset, empty, ``unix``, ...) is the local bed: the guests' hops, which are the
  bed hosts ``test1`` and ``test2``, in the ``unix`` lab, on the running kernel and its own build
  tree.

The architecture is the machine's in both: a guest runs the architecture of the machine that
hosts it.

``otto test`` runs as a child process whose environment is built from scratch, so it never sees
``BED_LABS``. :meth:`ModuleHosts.child_env` is the one way the choice reaches it, and
:func:`module_hosts` reads that variable first, so the child decides exactly as its parent did.

:func:`require_kernel_release` is the check every suite makes before it loads anything: each
host's own ``uname -r`` must be the definition's release.
"""

import asyncio
import json
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CHILD_ENV = "BED_MODULE_HOSTS"
"""The variable that carries a resolved :class:`ModuleHosts` to a child process.

Not an ``OTTO_`` name: the suites strip undeclared ``OTTO_*`` variables from their own
environment, and this one is set for a child, never inherited."""

HEADERS_ROOT = Path("/usr/src")
"""Where a distribution's kernel headers package puts its build tree."""

MODULES_ROOT = Path("/lib/modules")
"""Where the running kernel's own build tree is linked from."""


class KernelReleaseError(RuntimeError):
    """A host runs another kernel than the one the modules were built for."""


@dataclass(frozen=True)
class ModuleHosts:
    """Where the module suites run and what they build for.

    ``ids`` are host ids of the lab ``lab``, in the order of the bed's hops. ``kernel_release`` is
    what ``uname -r`` prints on each of them and what the modules' vermagic names. ``arch`` is
    ``uname -m``. ``build_tree`` is the kernel tree the modules are built against.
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

    def child_env(self) -> dict[str, str]:
        """The environment a child process needs to resolve this same definition."""
        return {
            CHILD_ENV: json.dumps(
                {
                    "lab": self.lab,
                    "ids": list(self.ids),
                    "kernel_release": self.kernel_release,
                    "arch": self.arch,
                    "build_tree": str(self.build_tree),
                }
            )
        }


def _from_child_env(raw: str) -> ModuleHosts:
    """Decode what :meth:`ModuleHosts.child_env` wrote, refusing a malformed value by name."""
    try:
        data = json.loads(raw)
        first, second = data["ids"]
        return ModuleHosts(
            lab=str(data["lab"]),
            ids=(str(first), str(second)),
            kernel_release=str(data["kernel_release"]),
            arch=str(data["arch"]),
            build_tree=Path(data["build_tree"]),
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"{CHILD_ENV} is not a module-host definition: {raw!r}") from exc


def module_hosts(environ: "Mapping[str, str] | None" = None) -> ModuleHosts:
    """Return the module hosts of this run, from *environ* (the process's when None).

    The child variable decides when it is set. Otherwise the view in ``BED_LABS`` does: it names
    the module guests' lab, or the run is on the local bed.
    """
    env = os.environ if environ is None else environ
    if env.get(CHILD_ENV):
        return _from_child_env(env[CHILD_ENV])
    # Imported here, not at the top: a child process that only decodes CHILD_ENV needs neither the
    # guest table nor the bed's view helpers, and the checkout's scripts may not be on its path.
    from scripts._lab_document import lab_names
    from scripts.render_chaos_guest_seed import GUESTS
    from tests._fixtures.bed_parts import UNIX_LAB
    from tests._fixtures.lease_env import VIEW_ENV

    first, second = sorted((g for g in GUESTS.values() if g.launcher), key=lambda g: g.hop)
    machine = os.uname()
    if first.lab in lab_names(env.get(VIEW_ENV, "")):
        release = first.kernel_release
        return ModuleHosts(
            lab=first.lab,
            ids=(first.host_id, second.host_id),
            kernel_release=release,
            arch=machine.machine,
            build_tree=HEADERS_ROOT / f"linux-headers-{release}",
        )
    return ModuleHosts(
        lab=UNIX_LAB,
        ids=(first.hop, second.hop),
        kernel_release=machine.release,
        arch=machine.machine,
        build_tree=MODULES_ROOT / machine.release / "build",
    )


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
