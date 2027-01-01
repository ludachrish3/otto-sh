"""Copies of one bed guest (``scripts/bed/guest_copies.py``): addresses, lab entry, bed file."""

import copy as copying
import dataclasses
import ipaddress
import json
import re
import subprocess
import sys

import pytest

from scripts.bed import guest_copies
from scripts.bed.guest_copies import MAX_COPIES, BedFile, Copy, expand, overlay, parse_counts
from tests._fixtures.labdata import host_data, lab_data_dir, lab_document
from tests._fixtures.paths import CHECKOUT_ROOT

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

FIRST = Copy(
    element="bb1350",
    number=1,
    ip="198.51.100.17",
    host_ip="198.51.100.18",
    tap="bbeth-1350",
    console_port=2450,
    key="1.35.0",
)


def _bed() -> BedFile:
    return BedFile(copies=expand(FIRST, 3), shared_cpu={"bb1350": "test4"}, own_bed=True)


def test_the_first_copy_here_is_the_labs_guest():
    entry = host_data("bb1350")

    assert entry["ip"] == FIRST.ip
    assert entry["console_options"]["port"] == FIRST.console_port


def test_one_copy_is_the_guest_itself():
    assert expand(FIRST, 1) == (FIRST,)


def test_the_third_copy():
    assert expand(FIRST, 3)[2] == Copy(
        element="bb1350",
        number=3,
        ip="198.51.100.113",
        host_ip="198.51.100.114",
        tap="bbeth-1350-3",
        console_port=2452,
        key="1.35.0-3",
    )


def test_a_guest_without_a_console_gets_none_on_every_copy():
    first = dataclasses.replace(FIRST, console_port=None)

    assert {one.console_port for one in expand(first, MAX_COPIES)} == {None}


@pytest.mark.parametrize("count", [0, -1, MAX_COPIES + 1])
def test_a_count_outside_the_range_is_refused(count):
    with pytest.raises(ValueError, match=str(count)):
        expand(FIRST, count)


def test_only_a_first_copy_expands():
    with pytest.raises(ValueError, match="number"):
        expand(expand(FIRST, 2)[1], 2)


def test_a_tap_name_too_long_for_the_kernel_is_refused():
    first = dataclasses.replace(FIRST, tap="bbeth-135000000")

    with pytest.raises(ValueError, match="15"):
        expand(first, 2)


def _walk(node):
    """Every ``(key, value)`` and list item of a decoded JSON document."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield key, value
            yield None, key
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield None, value
            yield from _walk(value)


def _lab_documents():
    for tree in sorted(lab_data_dir().iterdir()):
        yield lab_document(tree.name)
        inventory = tree / "inventory.json"
        if inventory.is_file():
            yield json.loads(inventory.read_text(encoding="utf-8"))


def test_the_copies_are_apart_from_each_other_and_from_every_lab_entry():
    copies = expand(FIRST, MAX_COPIES)
    for field in ("number", "ip", "host_ip", "tap", "console_port", "key"):
        assert len({getattr(one, field) for one in copies}) == MAX_COPIES, field
    nets = [ipaddress.ip_network(f"{one.ip}/30", strict=False) for one in copies]
    assert not any(a.overlaps(b) for i, a in enumerate(nets) for b in nets[i + 1 :])
    for one, net in zip(copies, nets, strict=True):
        assert list(net.hosts()) == [
            ipaddress.ip_address(one.ip),
            ipaddress.ip_address(one.host_ip),
        ]

    strings, ports = set(), set()
    for document in _lab_documents():
        for key, value in _walk(document):
            if isinstance(value, str):
                strings.add(value)
            elif key == "port" and isinstance(value, int):
                ports.add(value)
    addresses = {
        ipaddress.ip_address(found)
        for text in strings
        for found in re.findall(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", text)
    }
    # The reads found what they are meant to hold the copies apart from.
    assert ipaddress.ip_address(FIRST.host_ip) in addresses
    assert FIRST.tap in strings
    assert FIRST.console_port in ports

    # Copy 1 is the lab's own guest; the others must be in no lab file at all.
    for one, net in zip(copies[1:], nets[1:], strict=True):
        assert not [address for address in addresses if address in net], one
        assert one.tap not in strings
        assert one.console_port not in ports


def test_the_first_copys_entry_is_the_labs():
    entry = host_data("bb1350")

    laid = overlay(entry, FIRST)

    assert laid == entry
    assert laid is not entry
    assert laid["interfaces"] is not entry["interfaces"]


def test_another_copys_entry_differs_in_its_addresses_alone():
    entry = host_data("bb1350")
    before = copying.deepcopy(entry)

    laid = overlay(entry, expand(FIRST, 3)[2])

    expected = copying.deepcopy(before)
    expected["ip"] = "198.51.100.113"
    expected["interfaces"]["eth0"] = {"ip": "198.51.100.113", "subnet": "198.51.100.112/30"}
    expected["console_options"]["port"] = 2452
    assert laid == expected
    assert entry == before


def test_an_entry_without_console_or_interfaces_gets_the_address():
    laid = overlay({"ip": FIRST.ip}, expand(FIRST, 2)[1])

    assert laid == {"ip": "198.51.100.109"}


@pytest.mark.parametrize(
    "extra",
    [
        {"snmp_options": {"server": FIRST.ip}},
        {"note": f"reached at {FIRST.ip}."},
        {"interfaces": {"eth0": {"ip": FIRST.ip}, "eth1": {"ip": FIRST.ip}}},
        {"interfaces": {"eth0": FIRST.ip}},
    ],
)
def test_the_old_address_anywhere_else_is_refused(extra):
    with pytest.raises(ValueError, match=re.escape(FIRST.ip)):
        overlay({"ip": FIRST.ip, **extra}, expand(FIRST, 2)[1])


def test_a_longer_address_is_not_the_old_one():
    entry = {"ip": "198.51.100.1", "other": "198.51.100.17"}
    second = expand(dataclasses.replace(FIRST, ip="198.51.100.1"), 2)[1]

    assert overlay(entry, second)["other"] == "198.51.100.17"


def test_a_console_port_the_copy_cannot_replace_is_refused():
    second = expand(dataclasses.replace(FIRST, console_port=None), 2)[1]

    with pytest.raises(ValueError, match="console"):
        overlay(host_data("bb1350"), second)


def test_counts():
    assert parse_counts("") == {}
    assert parse_counts("bb1350=4,x=2") == {"bb1350": 4, "x": 2}


@pytest.mark.parametrize(
    ("text", "bad"),
    [
        ("bb1350", "bb1350"),
        ("bb1350=", "bb1350="),
        ("=4", "=4"),
        ("bb1350=four", "bb1350=four"),
        ("bb1350=0", "bb1350=0"),
        ("bb1350=9", "bb1350=9"),
        ("bb1350=-1", "bb1350=-1"),
        ("bb1350=4=5", "bb1350=4=5"),
        ("bb1350=4,", "''"),
        ("x=2, bb1350=4", " bb1350=4"),
        ("x=2,x=3", "x=3"),
    ],
)
def test_bad_counts_name_the_bad_part(text, bad):
    with pytest.raises(ValueError, match=re.escape(bad)):
        parse_counts(text)


def test_the_bed_file_reads_back_as_written(tmp_path):
    path = tmp_path / "bed.json"

    guest_copies.write(path, _bed())

    assert guest_copies.read(path) == _bed()
    assert list(tmp_path.iterdir()) == [path]


def test_a_failed_write_leaves_the_old_file_and_nothing_else(tmp_path, monkeypatch):
    path = tmp_path / "bed.json"
    guest_copies.write(path, _bed())

    def refuse(source, target):
        raise OSError("no replace")

    monkeypatch.setattr(guest_copies.Path, "replace", refuse)
    with pytest.raises(OSError, match="no replace"):
        guest_copies.write(path, BedFile(copies=(), shared_cpu={}, own_bed=False))

    assert guest_copies.read(path) == _bed()
    assert list(tmp_path.iterdir()) == [path]


def test_a_missing_file_raises(tmp_path):
    with pytest.raises(OSError, match=r"bed\.json"):
        guest_copies.read(tmp_path / "bed.json")


def test_a_truncated_file_raises(tmp_path):
    path = tmp_path / "bed.json"
    guest_copies.write(path, _bed())
    text = path.read_text(encoding="utf-8")
    path.write_text(text[: len(text) // 2], encoding="utf-8")

    with pytest.raises(ValueError, match=r"bed\.json"):
        guest_copies.read(path)


def _without_own_bed(data):
    del data["own_bed"]


def _text_as_own_bed(data):
    data["own_bed"] = "yes"


def _copy_without_a_key(data):
    del data["copies"][0]["key"]


def _copy_with_a_text_number(data):
    data["copies"][0]["number"] = "1"


def _group_that_is_no_name(data):
    data["shared_cpu"]["bb1350"] = 4


def _unknown_field(data):
    data["accelerator"] = "kvm"


@pytest.mark.parametrize(
    "spoil",
    [
        _without_own_bed,
        _text_as_own_bed,
        _copy_without_a_key,
        _copy_with_a_text_number,
        _group_that_is_no_name,
        _unknown_field,
    ],
)
def test_a_file_of_another_shape_raises(tmp_path, spoil):
    path = tmp_path / "bed.json"
    guest_copies.write(path, _bed())
    data = json.loads(path.read_text(encoding="utf-8"))
    spoil(data)
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(ValueError, match=r"bed\.json"):
        guest_copies.read(path)


def test_it_imports_with_the_standard_library_alone():
    """The guest script's table call runs it under the host container's system Python."""
    code = (
        "import sys; before = set(sys.modules); import scripts.bed.guest_copies; "
        "new = {name.split('.')[0] for name in set(sys.modules) - before}; "
        "print(sorted(new - set(sys.stdlib_module_names) - {'scripts'}))"
    )
    done = subprocess.run(
        [sys.executable, "-S", "-c", code],
        cwd=CHECKOUT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert (done.returncode, done.stdout.strip()) == (0, "[]"), done.stderr
