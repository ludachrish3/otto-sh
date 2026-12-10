"""A class that is not an options class is refused as ``options=``, by every entry point (#1942).

``OptionsClass`` is ``type[Any]``, so a type checker lets a plain class through
``instruction(options=...)`` and ``cli_command(options=...)``. Both refuse it
at decoration, in one place (``options_parameter`` calling
``otto.params.require_options_class``), with the same error; before, a
``cli_command`` silently dropped the class's flags. Each case raises before
anything is registered.
"""

import dataclasses
from typing import Any

import pytest

from otto.cli.registry import cli_command
from otto.errors import OttoError
from otto.instruction_catalog import instruction
from otto.params import OptionsRegistrationError, is_options_class


class _NotOptions:
    level: int = 0


@dataclasses.dataclass
class _Plain:
    level: int = 0


async def _takes(opts: _NotOptions) -> None: ...


class _Method:
    async def body(self, opts: _NotOptions) -> None: ...


def _standalone(cls: Any) -> None:
    instruction(options=cls)(_takes)


def _project_method(cls: Any) -> None:
    instruction(options=cls)(_Method.body)


def _command(cls: Any) -> None:
    cli_command(options=cls)(_takes)


@pytest.mark.parametrize(
    "enter",
    [_standalone, _project_method, _command],
    ids=["instruction", "project-instruction", "cli_command"],
)
@pytest.mark.parametrize(
    "cls", [_NotOptions, _NotOptions(), "Opts"], ids=["class", "instance", "str"]
)
def test_each_entry_point_refuses_what_is_not_an_options_class(enter: Any, cls: Any) -> None:
    with pytest.raises(OptionsRegistrationError) as caught:
        enter(cls)
    message = str(caught.value)
    assert "_takes" in message or "body" in message
    assert "not an options class" in message
    assert "@otto.options" in message
    assert "@dataclasses.dataclass" in message
    assert isinstance(caught.value, OttoError)


def test_the_refusal_names_the_class() -> None:
    with pytest.raises(OptionsRegistrationError, match=r"options=_NotOptions, which is not"):
        _standalone(_NotOptions)


def test_a_dataclass_type_is_an_options_class_and_an_instance_is_not() -> None:
    assert is_options_class(_Plain)
    assert not is_options_class(_Plain())
    assert not is_options_class(_NotOptions)
