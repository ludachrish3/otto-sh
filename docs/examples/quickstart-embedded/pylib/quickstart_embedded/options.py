"""The embedded track's options classes: the four kinds, one per class.

Plain ``@otto.options``: the init module registers each by name, so this
module, and pydantic's validation of it, loads only under a command that
offers one of its classes' flags. Every name starts with ``embedded``, so this
project shares an ``OTTOPATH`` with any other quickstart.
"""

from typing import Annotated

import typer

import otto

# doc: begin option-kinds


@otto.options
class EmbeddedOptions:
    """Flags every otto command takes (``verbs=otto.EVERY_VERB``)."""

    embedded_greeting: Annotated[str, typer.Option(help="What the samples greet with.")] = "hello"


@otto.options
class EmbeddedSuiteOptions:
    """Flags only ``otto test`` takes (``verbs=["test"]``)."""

    embedded_rounds: Annotated[int, typer.Option(help="Times the test greets.")] = 1


@otto.options
class EmbeddedRunOptions:
    """Flags every ``otto run`` instruction takes (``verbs=["run"]``)."""

    embedded_loud: Annotated[bool, typer.Option(help="Shout the greeting.")] = False


@otto.options
class EmbeddedGreetOptions:
    """Flags only ``otto run embedded-greet`` takes (``verbs=["run embedded-greet"]``)."""

    embedded_name: Annotated[str, typer.Option(help="Who the greeting is for.")] = "world"


# doc: end option-kinds
