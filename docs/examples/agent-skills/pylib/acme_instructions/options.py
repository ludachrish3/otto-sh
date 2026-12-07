"""Options classes: each field is a flag on the commands its `verbs=` names."""

from typing import Annotated

import typer

import otto


@otto.options(verbs=["test", "run acme-disk"])
class DiskOptions:
    """Flags `otto test` and `otto run acme-disk` take."""

    acme_mount: Annotated[str, typer.Option("--acme-mount", help="Mount point to check.")] = "/"
