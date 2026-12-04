"""The shell track's options classes: the four kinds, one per class.

Plain ``@otto.options``: the init module registers each by name, so this
module, and pydantic's validation of it, loads only under a command that
offers one of its classes' flags. Every name starts with ``shell``, so this
project shares an ``OTTOPATH`` with any other quickstart.
"""

from typing import Annotated

import typer
from pydantic import Field

import otto

# doc: begin option-kinds


@otto.options
class ShellOptions:
    """Flags every otto command takes (``verbs=otto.EVERY_VERB``)."""

    shell_timeout: Annotated[float, typer.Option(help="Seconds each tool may run on dut.")] = Field(
        default=30.0, gt=0
    )


@otto.options
class ShellSuiteOptions:
    """Flags only ``otto test`` takes (``verbs=["test"]``)."""

    shell_rounds: Annotated[
        int, typer.Option(help="Times TestOptionKinds runs each tool on dut.")
    ] = 1


@otto.options
class ShellRunOptions:
    """Flags every ``otto run`` instruction takes (``verbs=["run"]``)."""

    shell_json: Annotated[
        bool, typer.Option(help="Log the instruction's result as one JSON object.")
    ] = False


@otto.options
class ShellCountOptions:
    """Flags only ``otto run shell-count`` takes (``verbs=["run shell-count"]``)."""

    shell_text: Annotated[str, typer.Option(help="The text shell-count counts.")] = "hello world"


# doc: end option-kinds
