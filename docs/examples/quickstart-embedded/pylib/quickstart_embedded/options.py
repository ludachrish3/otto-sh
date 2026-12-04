"""The embedded track's options classes: the four kinds, one per class.

Plain ``@otto.options``: the init module registers each by name, so this
module, and pydantic's validation of it, loads only under a command that
offers one of its classes' flags. Every name starts with ``embedded``, so this
project shares an ``OTTOPATH`` with any other quickstart.
"""

from typing import Annotated

import typer
from pydantic import Field

import otto

# doc: begin option-kinds


@otto.options
class EmbeddedOptions:
    """Flags every otto command takes (``verbs=otto.EVERY_VERB``)."""

    embedded_timeout: Annotated[
        float, typer.Option(help="Seconds each call to the extension may take on dut.")
    ] = Field(default=30.0, gt=0)


@otto.options
class EmbeddedSuiteOptions:
    """Flags only ``otto test`` takes (``verbs=["test"]``)."""

    embedded_rounds: Annotated[
        int, typer.Option(help="Times TestOptionKinds calls the extension on dut.")
    ] = 1


@otto.options
class EmbeddedRunOptions:
    """Flags every ``otto run`` instruction takes (``verbs=["run"]``)."""

    embedded_json: Annotated[
        bool, typer.Option(help="Log the instruction's result as one JSON object.")
    ] = False


@otto.options
class EmbeddedCallOptions:
    """Flags only ``otto run embedded-call`` takes (``verbs=["run embedded-call"]``)."""

    embedded_fn: Annotated[str, typer.Option(help="The exported function embedded-call calls.")] = (
        "op_clamp_in"
    )


# doc: end option-kinds
