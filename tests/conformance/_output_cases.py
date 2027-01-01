"""Which output cases a cell's host is asked, and how a reply is compared with them.

The selection and the comparison of the output contract
(``tests/conformance/test_output_contract.py``), here so every contract that
issues output cases asks the same cases and judges them the same way: the log
contract issues them under each log mode, and the frame contract issues them
under each terminal mode a cell offers. Two copies would let one contract
start expecting what the other no longer does.

Every assertion a caller makes about these is its own; this module asserts
nothing.
"""

import dataclasses
from collections.abc import Mapping
from typing import Literal

from otto.host.limitation import Limitation
from otto.result import CommandResult
from otto.testing import OutputCase
from tests.conformance._vocabulary import OutputArm, Vocabulary


def mismatches(got: "list[CommandResult]", cases: "list[OutputCase]") -> "list[str]":
    """One line per case whose result's ``(output, retcode)`` is not the case's, or that did
    not complete: a result that ran out of time is never a case's value, whatever it holds."""
    if len(got) != len(cases):
        return [f"{len(got)} results for {len(cases)} cases"]
    return [
        f"{case.id}: got ({result.output!r}, {result.retcode})"
        f"{', timed out' if result.timed_out else ''}, "
        f"expected ({case.value!r}, {case.retcode})"
        for result, case in zip(got, cases, strict=True)
        if result.timed_out or (result.output, result.retcode) != (case.value, case.retcode)
    ]


_IAC = 0xFF


def carried_unescaped(writes: bytes) -> bytes:
    """*writes* as a console whose server does not escape 0xFF delivers it.

    What :data:`otto.host.options.UNESCAPED_IAC` declares, as replayed
    through telnetlib3 5.0.1 and otto's reader
    (``tests/unit/host/test_console_unescaped_iac.py`` pins this model
    against those replays, case by case). A 0xFF is read as the start of a
    telnet command and lost with that command's bytes:

    - followed by 0xFF: one 0xFF arrives;
    - followed by 0xFB-0xFE (WILL/WONT/DO/DONT): those two bytes and the
      option byte after them are lost;
    - followed by 0xF1-0xF9: those two bytes are lost;
    - followed by any other byte except 0xFA (0xF0 included): only the 0xFF
      is lost.

    Raises:
        ValueError: a 0xFF followed by 0xFA (subnegotiation: everything after
            it is swallowed until a 0xFF 0xF0, so what arrives depends on the
            rest of the stream, the prompt included), or a 0xFF as the last
            byte (what follows it is not in *writes*).
    """
    out = bytearray()
    i = 0
    while i < len(writes):
        byte = writes[i]
        if byte != _IAC:
            out.append(byte)
            i += 1
            continue
        if i + 1 == len(writes):
            raise ValueError("0xFF as the last byte: what arrives depends on the bytes after it")
        verb = writes[i + 1]
        if verb == _IAC:
            out.append(_IAC)
            i += 2
        elif verb == 0xFA:
            raise ValueError(
                "0xFF then 0xFA: all output after it is swallowed until a 0xFF 0xF0 arrives"
            )
        elif 0xFB <= verb <= 0xFE:
            i += 3
        elif 0xF1 <= verb <= 0xF9:
            i += 2
        else:
            i += 1
    return bytes(out)


def declared_exact_output(host: object) -> "Limitation | None":
    """The output limitation *host*'s console declares, when its term is ``console``.

    The one lookup is :attr:`ConsoleOptions.exact_output
    <otto.host.options.ConsoleOptions.exact_output>`; a host on another term
    reaches no console server, and a host with no console options has none.
    """
    if getattr(host, "term", None) != "console":
        return None
    options = getattr(host, "console_options", None)
    return None if options is None else options.exact_output


@dataclasses.dataclass(frozen=True)
class ArmCases:
    """The output arm one route runs, and the cases it expects there."""

    arm: OutputArm
    cases: "list[OutputCase]"


def unescaped(told: "Mapping[str, object] | None") -> bool:
    """Whether *told*, the expected results' answer for ``exec-output-exact`` on a route, says
    that the byte 0xFF is sent unescaped there."""
    return (told or {}).get("unescaped") == "0xFF"


def arm_cases(words: Vocabulary, told: "Mapping[str, object] | None") -> ArmCases:
    """The arm a route of *words* runs and the cases it expects there, *told* what the expected
    results say of it.

    Where 0xFF is sent :func:`unescaped`, the shipped table with each 0xFF row expected as such
    a console carries it, and every other row exactly as written. A userland with an arm of its
    own (a Zephyr shell's) keeps it.
    """
    cases = words.output_cases
    if not unescaped(told) or words.output_arm is not OutputArm.SHIPPED_TABLE:
        return ArmCases(arm=words.output_arm, cases=cases)
    carried = [dataclasses.replace(case, writes=carried_unescaped(case.writes)) for case in cases]
    return ArmCases(arm=OutputArm.UNESCAPED_IAC, cases=carried)


Shape = Literal["no output", "one line", "many lines"]
"""How many lines a case's value holds: none, one, or more than one."""

SHAPES: "tuple[Shape, ...]" = ("no output", "one line", "many lines")
"""Every shape, in the order a report names them."""


def shape_of(case: OutputCase) -> Shape:
    """How many lines *case*'s value holds, read off the value the case owes."""
    if case.value == "":
        return "no output"
    return "one line" if len(case.value.split("\n")) == 1 else "many lines"


def first_of_each_shape(cases: "list[OutputCase]") -> "dict[Shape, OutputCase]":
    """The first of *cases* of each shape, for the shapes *cases* holds, in :data:`SHAPES` order."""
    found: "dict[Shape, OutputCase]" = {}
    for case in cases:
        found.setdefault(shape_of(case), case)
    return {shape: found[shape] for shape in SHAPES if shape in found}


def planted_case(words: Vocabulary, token: str) -> OutputCase:
    """The output case of *words*' plant for *token*: the command, its exact value and its code.

    The plant is :attr:`~tests.conformance._vocabulary.Vocabulary.distinct_answer_template`,
    a ``printf`` on a POSIX shell and an unknown command a Zephyr shell quotes
    back; its value and code are the vocabulary's own, so :func:`mismatches`
    judges it exactly on every family.
    """
    value = words.distinct_answer_value_template.format(token=token)
    return OutputCase(
        id=f"plant {token}",
        command=words.distinct_answer_template.format(token=token),
        writes=f"{value}\n".encode(),
        retcode=words.distinct_answer_code,
    )
