"""What one kmodcov guest's kernel checks and offers, read from its pinned configuration.

The configuration is the published ``<guest>-config`` asset, verified against the pin
file. It is fetched when a function here is called, so nothing here may be called while
tests are collected: collection also runs where the assets are not.
"""

import re
from dataclasses import dataclass

from tests._fixtures.kmodcov_guests import asset, config_asset, kernel_entry, load_guest_recipe

FAIL_NTH_SINCE = (4, 14)
"""The first release whose injector can fail exactly the nth allocation of a task."""


@dataclass(frozen=True)
class ImageChecks:
    """The checks a guest's kernel runs and the files it offers.

    A lane asks the guest for each one named here, and a guest that does not offer what
    its configuration promises fails the lane.
    """

    lock_prover: bool
    leak_detector: bool
    address_checker: bool
    slab_debug: bool
    fault_injection: bool
    """The injector can be aimed through debugfs, at one task."""
    fail_nth: bool
    sysrq: bool
    drop_caches: bool


def config_values(config: str) -> "dict[str, str]":
    """Return every option *config* sets, without its ``CONFIG_``; an unset one is absent."""
    return dict(re.findall(r"^CONFIG_(\w+)=(\S+)", config, re.MULTILINE))


def checks_of(config: str, version: str) -> ImageChecks:
    """Return what a kernel of release *version* built with *config* checks and offers."""
    on = {name for name, value in config_values(config).items() if value == "y"}
    major, minor = (int(part) for part in version.split(".")[:2])
    injector = "FAULT_INJECTION_DEBUG_FS" in on
    return ImageChecks(
        lock_prover="PROVE_LOCKING" in on,
        leak_detector="DEBUG_KMEMLEAK" in on and "DEBUG_KMEMLEAK_DEFAULT_OFF" not in on,
        address_checker="KASAN" in on,
        slab_debug=bool({"DEBUG_SLAB", "SLUB_DEBUG_ON"} & on),
        fault_injection=injector,
        fail_nth=injector and (major, minor) >= FAIL_NTH_SINCE,
        sysrq="MAGIC_SYSRQ" in on,
        # The 2.6.16 guests have no /proc/sys at all.
        drop_caches="PROC_SYSCTL" in on,
    )


def guest_config(guest_id: str) -> str:
    """Return the text of *guest_id*'s pinned kernel configuration."""
    return asset(config_asset(guest_id)).read_text(errors="replace")


def image_checks(guest_id: str) -> ImageChecks:
    """Return what published guest *guest_id*'s kernel checks and offers."""
    version = kernel_entry(load_guest_recipe(), guest_id)["version"]
    return checks_of(guest_config(guest_id), version)
