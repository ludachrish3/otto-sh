"""kmodcov.lds leaves every output section it declares at address 0 in the ``ld -r`` output.

A relocatable object's sections normally sit at address 0. An output section a
linker script declares without an address gets the location counter instead
(after ``.data``, say), and 2.6.25's modpost reads an i386 REL addend at
``sh_offset + r_offset - sh_addr``: a non-zero ``sh_addr`` sends it out of the
section and it crashes. The objects here are built with the host's own gcc and
ld; the address rule is the linker's, not the ISA's.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

LDS = CHECKOUT_ROOT / "src" / "otto" / "kmodcov" / "kmodcov.lds"


def _require(*tools: str) -> None:
    """Fail naming the host tools these pins need, rather than a FileNotFoundError."""
    missing = [tool for tool in tools if shutil.which(tool) is None]
    if missing:
        pytest.fail(f"these pins need {', '.join(missing)} on PATH (gcc, binutils, make)")


def _declared_sections(text: "str | None" = None) -> list[str]:
    """Every output section the script declares, whatever address expression it carries."""
    text = re.sub(r"/\*.*?\*/", "", LDS.read_text() if text is None else text, flags=re.DOTALL)
    return re.findall(r"^\s*(\.[\w.]+)\b[^:{};\n]*:", text, re.MULTILINE)


def _addresses(obj: Path) -> dict[str, int]:
    out = subprocess.run(
        ["readelf", "-SW", str(obj)], check=True, capture_output=True, text=True
    ).stdout
    found = {}
    for line in out.splitlines():
        m = re.match(r"\s*\[\s*\d+\]\s+(\S+)\s+\S+\s+([0-9a-f]+)\s", line)
        if m:
            found[m.group(1)] = int(m.group(2), 16)
    return found


def test_the_section_parser_keeps_a_section_with_any_address():
    script = (
        "SECTIONS {\n"
        "    .a : { *(.a) }\n"
        "    .b 0x100 : { *(.b) }\n"
        "    .c ALIGN(4) (NOLOAD) : { *(.c) }\n"
        "    .d 0 : { *(.d) }\n"
        "}\n"
    )
    assert _declared_sections(script) == [".a", ".b", ".c", ".d"]


def test_the_script_declares_the_init_array():
    assert _declared_sections() == [".init_array"]


def test_every_declared_section_sits_at_address_0_after_ld_r(tmp_path: Path):
    _require("gcc", "ld", "readelf")
    src = tmp_path / "unit.c"
    # Data before the constructor, so a section placed by the location counter lands past it.
    src.write_text(
        "int table[64] = {1};\n"
        "static void ctor(void) { table[1] = 2; }\n"
        '__attribute__((section(".init_array.00100"), used))\n'
        "static void (*entry)(void) = ctor;\n"
    )
    obj = tmp_path / "unit.o"
    subprocess.run(["gcc", "-c", "-O0", str(src), "-o", str(obj)], check=True)
    linked = tmp_path / "linked.o"
    subprocess.run(["ld", "-r", "-T", str(LDS), "-o", str(linked), str(obj)], check=True)
    addresses = _addresses(linked)
    for section in _declared_sections():
        assert section in addresses, (section, addresses)
        assert addresses[section] == 0, (section, hex(addresses[section]))
