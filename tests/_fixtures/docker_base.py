"""The base image the sample docker images build FROM, and making sure a daemon holds it.

BuildKit resolves a ``FROM`` reference against the daemon's own image store
first: when the daemon holds the image, the build makes no request to a
registry. When it does not, every build asks Docker Hub for the reference's
metadata and a token, so a DNS or uplink blip on the bed fails the docker lane
(#2095). :func:`ensure_image` is the check that keeps the bed on the first
path: the docker fixtures run it on the parent they lease, before any build.

Every sample Dockerfile (``tests/project*/docker/``) and every test that runs or
writes an image FROM alpine names :data:`SAMPLE_BASE_IMAGE`;
``tests/unit/docker/test_sample_base_image.py`` pins the Dockerfiles to it.
"""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from otto.host.host import BaseHost

SAMPLE_BASE_IMAGE = "alpine:3.20"
"""The one base image of the sample projects' Dockerfiles and the tests' own alpine containers."""

PULL_TIMEOUT_S = 300
"""How long the one pull of a missing base image may take: a runaway bound, read by no assertion."""


def ensure_image_command(image: str) -> str:
    """The shell line that leaves *image* on the daemon: nothing when it is there, else one pull.

    ``docker image inspect`` reads the daemon's store and asks no registry, so
    a daemon that holds *image* answers it with no network at all.
    """
    quoted = shlex.quote(image)
    return f"docker image inspect --format . {quoted} >/dev/null 2>&1 || docker pull -q {quoted}"


async def ensure_image(parent: BaseHost, image: str = SAMPLE_BASE_IMAGE) -> None:
    """Make sure the docker daemon on *parent* holds *image*, pulling it once if it does not.

    Raises:
        RuntimeError: *image* was not there and the pull failed; the message
            names the host, the image and docker's own output.
    """
    result = await parent.exec(ensure_image_command(image), timeout=PULL_TIMEOUT_S)
    if not result.status.is_ok:
        raise RuntimeError(
            f"{parent.id}'s docker daemon does not hold {image} and could not pull it, so the "
            f"docker tests cannot build without a registry. Load it on {parent.id} "
            f"(`docker pull {image}`, or `docker save` and `docker load` where the guest has "
            f"no route to the registry) and run again.\n{result.output}"
        )
