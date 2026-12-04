"""The docker track's options classes: the four kinds, one per class.

Plain ``@otto.options``: the init module registers each by name, so this
module, and pydantic's validation of it, loads only under a command that
offers one of its classes' flags. Every name starts with ``docker``, so this
project shares an ``OTTOPATH`` with any other quickstart.
"""

from typing import Annotated

import typer
from pydantic import Field

import otto

# doc: begin option-kinds


@otto.options
class DockerOptions:
    """Flags every otto command takes (``verbs=otto.EVERY_VERB``)."""

    docker_timeout: Annotated[float, typer.Option(help="Seconds each tool may run.")] = Field(
        default=30.0, gt=0
    )


@otto.options
class DockerSuiteOptions:
    """Flags only ``otto test`` takes (``verbs=["test"]``)."""

    docker_rounds: Annotated[int, typer.Option(help="Times TestOptionKinds runs banner.")] = 1


@otto.options
class DockerRunOptions:
    """Flags every ``otto run`` instruction takes (``verbs=["run"]``)."""

    docker_json: Annotated[
        bool, typer.Option(help="Log the instruction's result as one JSON object.")
    ] = False


@otto.options
class DockerBannerOptions:
    """Flags only ``otto run docker-banner`` takes (``verbs=["run docker-banner"]``)."""

    docker_text: Annotated[str, typer.Option(help="The text docker-banner hands banner.")] = (
        "hello world"
    )


# doc: end option-kinds
