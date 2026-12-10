"""Every place that takes an options class annotates it ``OptionsClass``, one alias (#1942).

``type[_typeshed.DataclassInstance]`` made pyright (and so Pylance in VS Code)
refuse an ``@otto.options`` class as ``instruction(options=...)``: pyright
gives a ``@dataclass_transform`` class no ``__dataclass_fields__``. ty accepts
it either way, so the type checker in ``make typecheck`` cannot catch a site
that goes back to the protocol; this test reads the annotations themselves.
The positive typing fixture
(``typing_fixtures/positive_instruction_options.py``) checks that the three
kinds of class pass under ty.
"""

import dataclasses
import inspect
from typing import Any, get_args

import pytest

from otto.cli.invoke import OwnOptions, prepare_command_target
from otto.cli.registry import cli_command
from otto.instruction_catalog import (
    InstructionEntry,
    ProjectInstruction,
    ProjectInstructionBody,
    ProjectInstructionMark,
    instruction,
    options_parameter,
)
from otto.params import (
    OptionsClass,
    OptionsOrigin,
    _pick,
    _problem,
    build_options,
    options_params,
    sensitive_field_names,
)

ALIAS = "OptionsClass"
"""The spelling every site's annotation must use."""

_PARAMETERS: "list[tuple[Any, str]]" = [
    (instruction, "options"),
    (cli_command, "options"),
    (prepare_command_target, "options_cls"),
    (options_parameter, "opts_cls"),
    (options_params, "opts_cls"),
    (build_options, "opts_cls"),
    (sensitive_field_names, "cls"),
    (_pick, "cls"),
    (_problem, "opts_cls"),
]

_FIELDS: "list[tuple[type, str]]" = [
    (InstructionEntry, "options_cls"),
    (ProjectInstructionMark, "options_cls"),
    (ProjectInstructionBody, "options_cls"),
    (OwnOptions, "cls"),
    (OptionsOrigin, "cls"),
]


def _spelled(annotation: object) -> str:
    """Return *annotation* as written: the string a postponed annotation is."""
    return annotation if isinstance(annotation, str) else repr(annotation)


def _assert_alias(annotation: object, where: str) -> None:
    """Fail unless *annotation* is the alias: evaluated (otto.params) or spelled in a string."""
    if annotation is OptionsClass:  # otto.params evaluates its own alias
        return
    spelled = _spelled(annotation)
    assert spelled.split(" | ")[0] == ALIAS, f"{where} is annotated {spelled!r}"
    assert "DataclassInstance" not in spelled


@pytest.mark.parametrize(("func", "name"), _PARAMETERS, ids=lambda v: getattr(v, "__name__", v))
def test_each_options_class_parameter_is_the_alias(func: Any, name: str) -> None:
    annotation = inspect.signature(func).parameters[name].annotation
    _assert_alias(annotation, f"{func.__name__}({name}=...)")


@pytest.mark.parametrize(("cls", "name"), _FIELDS, ids=lambda v: getattr(v, "__name__", v))
def test_each_options_class_field_is_the_alias(cls: type, name: str) -> None:
    field = {f.name: f for f in dataclasses.fields(cls)}[name]
    _assert_alias(field.type, f"{cls.__name__}.{name}")


def test_first_party_options_returns_the_alias() -> None:
    getter = inspect.getattr_static(ProjectInstruction, "first_party_options")
    assert _spelled(inspect.signature(getter.fget).return_annotation) == f"{ALIAS} | None"


def test_the_alias_takes_any_class_not_the_dataclass_protocol() -> None:
    """The alias is a class type over ``Any``, which an ``@dataclass_transform`` class satisfies."""
    assert get_args(OptionsClass) == (Any,)
