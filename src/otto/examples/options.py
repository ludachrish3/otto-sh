"""Reference ``@options`` classes (sample).

An options class holds the flags a command takes. In a project you register
each one from an init module (a module named in your ``init`` setting):

- ``ProjectOptions`` with ``@otto.options(verbs=otto.EVERY_VERB)``. Its flags
  are then on every command that accepts registered options.
- ``DeviceTestOptions`` with ``verbs=["test"]``, so its flags are on
  ``otto test`` alone.
- ``DeployInstructionOptions`` is one instruction's own ``options=`` class. It
  inherits ``ProjectOptions``, so each shared field stays one flag.

The classes below use plain ``@options``, so importing this module registers
nothing.

A test or an instruction that has ``ctx`` reads a class with
``ctx.options(DeviceTestOptions)``. Code with no context in hand, such as a
product's ``install``, reads it with ``otto.get_options(DeviceTestOptions)``.
``ctx.options(Cls)`` and ``otto.get_options(Cls)`` take the same options class
and return the same values: use ``ctx.options`` where you have ``ctx``, and
``otto.get_options`` where you do not. A class whose flags this command does
not offer reads any value given for a field of the same name, and its own
defaults for the rest.

The options guide's example registers ``Acme`` on every command and
``AcmeInstall`` on ``otto run install`` alone, and a declared product's
``install`` reads both with ``otto.get_options``, because it has no ``ctx``
(the guide's ``Agent``, linked below). Here the two classes are registered
and one is read in a block. This example removes the registrations again
afterwards; an init module never does:

>>> import otto
>>> from otto.params import OPTIONS, options_key
>>> @otto.options
... class Acme:
...     debug_level: int = 0
>>> @otto.options
... class AcmeInstall:
...     channel: str = "stable"
>>> otto.register_options(Acme, verbs=otto.EVERY_VERB)
>>> otto.register_options(AcmeInstall, verbs=["run install"])
>>> with otto.use_options(Acme(debug_level=3)):
...     print(otto.get_options(Acme).debug_level)
3
>>> OPTIONS.unregister(name=options_key(Acme))
>>> OPTIONS.unregister(name=options_key(AcmeInstall))

``@options`` (``from otto import options``) is otto's name for pydantic's
dataclass decorator: decorating a class with it makes the class a pydantic
dataclass, so its fields are validated at construction. It is not the standard
library's ``@dataclass``.

Copy this module as a starting point, or import these classes directly:

>>> from otto.examples.options import ProjectOptions, DeviceTestOptions
>>> ProjectOptions().device_type
'router'
>>> DeviceTestOptions(firmware="2.1").firmware
'2.1'
>>> from pydantic import ValidationError
>>> try:
...     ProjectOptions(retries=-1)
... except ValidationError:
...     print("rejected")
rejected

``register_options`` registers a class declared without ``verbs=``, exactly
as ``@options(verbs=[...])`` would have:

>>> from otto import register_options
>>> from otto.params import OPTIONS, options_key, verbs_for
>>> register_options(DeviceTestOptions, verbs=["test"])
>>> verbs_for(DeviceTestOptions)
['test']
>>> OPTIONS.unregister(name=options_key(DeviceTestOptions))

More on declaring and reading options:
https://otto-sh.readthedocs.io/en/stable/setup/options-classes.html
"""

from typing import Annotated

import typer
from pydantic import Field

from otto import options

__all__ = ["DeviceTestOptions", "ProjectOptions"]


@options
class ProjectOptions:
    """Project-wide options: register them for ``otto.EVERY_VERB``.

    Every field becomes a CLI flag on every command that accepts registered
    options.
    """

    device_type: Annotated[
        str,
        typer.Option(help="Type of device under test (e.g. 'router', 'switch')."),
    ] = "router"
    lab_env: Annotated[
        str,
        typer.Option(help="Lab environment to target (e.g. 'staging', 'production')."),
    ] = "staging"
    retries: Annotated[
        int,
        typer.Option(help="Connection retries (must be >= 0)."),
    ] = Field(default=3, ge=0)


@options
class DeviceTestOptions:
    """Test-only options: register them for ``["test"]``.

    They add ``--firmware`` and ``--check-interfaces/--no-check-interfaces``
    to ``otto test``: a ``bool`` field becomes an on/off flag pair.
    """

    firmware: Annotated[
        str,
        typer.Option(help="Firmware version to validate against."),
    ] = "latest"
    check_interfaces: Annotated[
        bool,
        typer.Option(help="Also check every interface's link state."),
    ] = True


@options
class DeployInstructionOptions(ProjectOptions):
    """Instruction options: inherits the project-wide flags and adds ``--debug/--no-debug``."""

    debug: Annotated[
        bool,
        typer.Option(help="Deploy debug products instead of field products."),
    ] = False
