"""The docker track's options classes: the four kinds, one per class.

Plain ``@otto.options``: the init module registers each by name, so this
module, and pydantic's validation of it, loads only under a command that
offers one of its classes' flags. Every name starts with ``docker``, so this
project shares an ``OTTOPATH`` with any other quickstart.
"""

from typing import Annotated

import typer

import otto

# doc: begin option-kinds


@otto.options
class DockerOptions:
    """Flags every otto command takes (``verbs=otto.EVERY_VERB``)."""

    docker_greeting: Annotated[str, typer.Option(help="What the samples greet with.")] = "hello"


@otto.options
class DockerSuiteOptions:
    """Flags only ``otto test`` takes (``verbs=["test"]``)."""

    docker_rounds: Annotated[int, typer.Option(help="Times the test greets.")] = 1


@otto.options
class DockerRunOptions:
    """Flags every ``otto run`` instruction takes (``verbs=["run"]``)."""

    docker_loud: Annotated[bool, typer.Option(help="Shout the greeting.")] = False


@otto.options
class DockerGreetOptions:
    """Flags only ``otto run docker-greet`` takes (``verbs=["run docker-greet"]``)."""

    docker_name: Annotated[str, typer.Option(help="Who the greeting is for.")] = "world"


# doc: end option-kinds
