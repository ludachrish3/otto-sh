"""The kernel-module track's options classes: the four kinds, one per class.

Plain ``@otto.options``: the init module registers each by name, so this
module, and pydantic's validation of it, loads only under a command that
offers one of its classes' flags. Every name starts with ``kmod``, so this
project shares an ``OTTOPATH`` with any other quickstart.
"""

from typing import Annotated

import typer
from pydantic import Field

import otto

# doc: begin option-kinds


@otto.options
class KmodOptions:
    """Flags every otto command takes (``verbs=otto.EVERY_VERB``)."""

    # No double quote: the product passes the line to insmod inside double quotes.
    kmod_line: Annotated[
        str, typer.Option(help="A line the module counts as it loads (insmod's line=).")
    ] = Field(default="", pattern=r'^[^"]*$')


@otto.options
class KmodSuiteOptions:
    """Flags only ``otto test`` takes (``verbs=["test"]``)."""

    kmod_rounds: Annotated[
        int, typer.Option(help="Times TestOptionKinds writes a line to the module on dut.")
    ] = 1


@otto.options
class KmodRunOptions:
    """Flags every ``otto run`` instruction takes (``verbs=["run"]``)."""

    kmod_json: Annotated[
        bool, typer.Option(help="Log the instruction's result as one JSON object.")
    ] = False


@otto.options
class KmodCountOptions:
    """Flags only ``otto run kmod-count`` takes (``verbs=["run kmod-count"]``)."""

    kmod_text: Annotated[str, typer.Option(help="The line kmod-count writes to the module.")] = (
        "hello world"
    )


# doc: end option-kinds
