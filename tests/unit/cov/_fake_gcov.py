"""A scripted stand-in for gcov, and the data-file pairs it is run over."""

import json
import stat
import struct
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from otto.coverage.pairing import Pair
from tests._fixtures.gcov_records import GCOV_FIXTURES

_SCRIPT = """#!{python}
import json, os, sys
directory = {directory!r}
help_text = {help_text!r}
if "--help" in sys.argv[1:]:
    counter = os.path.join(directory, "help_count")
    count = int(open(counter).read()) if os.path.exists(counter) else 0
    open(counter, "w").write(str(count + 1))
    sys.stdout.write(help_text)
    sys.exit(0)
with open(os.path.join(directory, "calls.jsonl"), "a") as log:
    log.write(json.dumps({{
        "argv": sys.argv[1:], "cwd": os.getcwd(), "cwd_listing": sorted(os.listdir(".")),
    }}) + "\\n")
data = [arg for arg in sys.argv[1:] if arg.endswith(".gcda")]
{body}
"""


def write_fake_gcov(directory: Path, *, help_text: str, body: str, name: str = "gcov") -> Path:
    """Write an executable fake gcov into *directory* and return its path.

    ``--help`` prints *help_text* and counts the call in ``help_count``;
    any other run logs its argv, working directory and that directory's
    listing to ``calls.jsonl``, then runs *body* with ``data`` bound to the
    arguments ending ``.gcda``.
    """
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / name
    script.write_text(
        _SCRIPT.format(
            python=sys.executable, directory=str(directory), help_text=help_text, body=body
        )
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


def calls(directory: Path) -> list[dict[str, Any]]:
    """Return every logged non-``--help`` run of the fake in *directory*, in order."""
    log = directory / "calls.jsonl"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines()]


def help_count(directory: Path) -> int:
    """Return how many times the fake in *directory* was asked ``--help``."""
    counter = directory / "help_count"
    return int(counter.read_text()) if counter.exists() else 0


def header(magic: bytes, stamp: int, version: bytes = b"B33*") -> bytes:
    """Return a 12-byte gcov file header: magic, format version, build stamp."""
    return magic + version + struct.pack("<I", stamp)


def _pair(directory: Path, rel: str, *, notes: bytes | None = None) -> Pair:
    """Write a ``.gcda``/``.gcno`` pair with matching headers under *directory* and return it.

    The data file lands under ``fetched/``, the notes under ``build/``;
    *notes* replaces the notes file's content.
    """
    gcda = directory / "fetched" / f"{rel}.gcda"
    gcno = directory / "build" / f"{rel}.gcno"
    gcda.parent.mkdir(parents=True, exist_ok=True)
    gcno.parent.mkdir(parents=True, exist_ok=True)
    gcda.write_bytes(header(b"adcg", 7))
    gcno.write_bytes(header(b"oncg", 7) if notes is None else notes)
    return Pair(gcda=gcda, rel=PurePosixPath(f"{rel}.gcda"), gcno=gcno)


def help_of(fixture_id: str) -> str:
    """Return the recorded ``--help`` text of a gcov fixture."""
    return (GCOV_FIXTURES / fixture_id / "help.txt").read_text(encoding="utf-8")
