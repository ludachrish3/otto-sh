"""The container-image suites' shared steps: install, exercise and uninstall on test3.

One copy for every project5 suite that drives the ``docker_image`` products
through their own verbs (``test_cov_container.py``, ``test_container_stop.py``).
"""

import shlex
from collections.abc import Sequence
from pathlib import Path

from otto.bootstrap import get_projects
from otto.host.docker_cli import image_rm_command, missing
from otto.host.unix_host import UnixHost

PRODUCTS = ("cov_container", "cov_container_ref")
"""The two container products, in install order: the tarball loads the image the reference runs."""

STOP_PRODUCTS = (*PRODUCTS, "cov_container_bind")
"""The stop suites' products: :data:`PRODUCTS`, then the bind-mounted one.

``cov_container_bind`` is declared only by the e2e's opt-in bind overlay
(``OTTOPATH=<project5>:<bind overlay>``), so only the stop suites see it.
"""

LOADED_IMAGE = "otto-cov-demo:e2e"
"""The image the tarball product loads (``docker/build.sh`` tags it).

Uninstall leaves it; :func:`uninstall_products` removes it.
"""

BIND_SRC = "/var/cov/otto-bind-src"
"""Where test3 holds ``docker/build-bind/``'s product; ``cov_container_bind`` mounts it at /opt."""


def project5_root() -> Path:
    """This project's root, as otto loaded it (the suite runs inside ``otto test``)."""
    return next(p.root for p in get_projects() if p.name == "project5")


async def exec_in(host: UnixHost, container: str, *args: str) -> str:
    """Run ``/opt/product ARGS`` inside *container* with ``docker exec``; return its output."""
    argv = " ".join(shlex.quote(a) for a in args)
    cmd = f"docker exec {shlex.quote(container)} /opt/product {argv}"
    result = await host.exec(cmd, timeout=30)
    if not result.status.is_ok:
        raise RuntimeError(f"{host.id}: {cmd} failed: {result.output}")
    return result.output


async def install_products(host: UnixHost, owner: str | None) -> None:
    """Prepare each product's ``cov_dir``, then ``host.install`` *owner*'s products.

    *owner* is the project whose products to install, ``None`` for every
    project's. ``Host.install`` passes over a product that is already installed
    (a running container), so calling this a second time is safe.
    """
    for product in host._owned_products(owner):
        cov_dir = shlex.quote(product.cov_dir)
        prepare = f"sudo mkdir -p {cov_dir} && sudo chmod 777 {cov_dir}"
        prepared = await host.exec(prepare, timeout=30)
        if not prepared.status.is_ok:
            raise RuntimeError(f"{host.id}: preparing {product.cov_dir} failed: {prepared.output}")
    result = await host.install(owner=owner)
    if not result.is_ok:
        raise RuntimeError(
            f"{host.id}: installing {owner or 'every'} products failed: {result.msg}"
        )


async def uninstall_products(host: UnixHost, names: Sequence[str]) -> None:
    """Haul the product logs, uninstall *names* in reverse order, then remove the loaded image.

    Uninstall only removes containers, so the image the tarball loaded is removed
    here, the way a user would (``docker image rm``), once no container runs off it.

    The logs come first, while the containers still exist: ``otto test`` never
    calls ``Host.uninstall()`` itself, so nothing else will haul them, and
    ``docker logs`` needs the container present.
    """
    hauled = await host.get_product_logs()
    if not hauled.is_ok:
        raise RuntimeError(f"{host.id}: hauling product logs failed: {hauled.msg}")
    for name in reversed(names):
        product = next(p for p in host.products if p.name == name)
        result = await product.uninstall(host)
        if not result.is_ok:
            raise RuntimeError(f"{host.id}: uninstalling {name} failed: {result.msg}")
    removed = await host.exec(image_rm_command([LOADED_IMAGE]), timeout=120)
    if not removed.status.is_ok and not missing(removed, "image"):
        raise RuntimeError(f"{host.id}: removing {LOADED_IMAGE} failed: {removed.output}")
