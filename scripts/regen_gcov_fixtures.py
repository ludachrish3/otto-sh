"""Regenerate the gcov capture fixtures under ``tests/unit/cov/data/gcov_capture``.

For each compiler in :data:`COMPILERS` this builds the sample in
``gcov_capture/sample`` with coverage (in a container for the old compilers,
on the dev VM for the rest), records the gcov binary's ``--help``, runs gcov
once per data file in an empty directory and keeps everything it printed and
wrote, and records lcov 2.0's tracefile for the same data as
``expected.info``. No gcov binary and no ``.gcda`` is checked in: they are
reproducible, and the binaries are GPL.

Usage: ``uv run python scripts/regen_gcov_fixtures.py [--work DIR] [--only ID ...]``.
The work directory is fixed by default so the absolute paths recorded in the
fixtures stay the same from one regeneration to the next.

Images are pulled one at a time and removed as soon as their fixture is built
(the ``gcc:<v>`` images are over 1 GB each); the run stops when the root
filesystem has under 2 GB free. Any failure of docker, the build or lcov stops
the run with the command and its stderr: never paper over one with an lcov
``--ignore-errors`` class or a hand edit of a generated file.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from otto.coverage.capture.gcov_run import choose_form, form_argv
from otto.coverage.merge.tracefile import read_info
from otto.host.toolchain_discovery import gcov_help_capabilities

CHECKOUT = Path(__file__).resolve().parents[1]
FIXTURES = CHECKOUT / "tests" / "unit" / "cov" / "data" / "gcov_capture"
SAMPLE = FIXTURES / "sample"
DEFAULT_WORK = Path("/tmp/otto-gcov-fixtures")  # noqa: S108 — fixed so recorded paths do not move
MIN_FREE_BYTES = 2 * 1024**3
REFERENCE_REPEATS = 8

_CENTOS7_SETUP = (
    "sed -i -e 's|^mirrorlist=|#mirrorlist=|' "
    "-e 's|^#\\s*baseurl=http://mirror.centos.org|baseurl=http://vault.centos.org|' "
    "/etc/yum.repos.d/CentOS-*.repo && yum -q -y install gcc gcc-c++ >/dev/null"
)


@dataclass(frozen=True)
class Compiler:
    """One fixture: where the sample is built, which gcov reads it, and the expected choice."""

    image: str | None
    """Container image to build in; ``None`` builds on the dev VM."""
    setup: str
    """Shell run in the container before the build (installs the compiler)."""
    cc: str
    cxx: str | None
    """A command word, or a shell command prefix that the dev VM build wraps in a script."""
    gcov: tuple[str, ...]
    """The gcov command on the dev VM; ignored for an image (its gcov is copied out)."""
    form: str
    options: list[str]


COMPILERS: dict[str, Compiler] = {
    "gcc-4.8.5": Compiler(
        "centos:7", _CENTOS7_SETUP, "gcc", "g++", (), "text", ["-b", "-c", "-p", "-a"]
    ),
    "gcc-4.9": Compiler(
        "gcc:4.9", "true", "gcc", "g++", (), "intermediate", ["-b", "-c", "-p", "-i"]
    ),
    "gcc-7": Compiler("gcc:7", "true", "gcc", "g++", (), "intermediate", ["-b", "-c", "-x", "-i"]),
    "gcc-8": Compiler("gcc:8", "true", "gcc", "g++", (), "intermediate", ["-b", "-c", "-x", "-i"]),
    "gcc-9": Compiler(
        None,
        "",
        "gcc-9",
        None,
        ("gcov-9",),
        "json",
        ["-b", "-c", "-x", "--json-format", "--stdout"],
    ),
    "gcc-13": Compiler(
        None,
        "",
        "gcc-13",
        "g++-13",
        ("gcov-13",),
        "json",
        ["-b", "-c", "-x", "--json-format", "--stdout"],
    ),
    "gcc-14": Compiler(
        None,
        "",
        "gcc-14",
        None,
        ("gcov-14",),
        "json",
        ["-b", "-c", "-x", "--json-format", "--stdout"],
    ),
    "clang-18": Compiler(
        None,
        "",
        "clang",
        # clang picks the newest GCC install, whose C++ headers the dev VM lacks; use g++-13's.
        'clang++ --gcc-install-dir="$(dirname "$(g++-13 -print-libgcc-file-name)")"',
        ("llvm-cov", "gcov"),
        "intermediate",
        ["-b", "-c", "-x", "-i"],
    ),
}


class RegenError(RuntimeError):
    """A step the fixtures cannot be trusted without failed."""


def reference_lcov_argv(directory: Path, gcov_tool: str, output: Path, config: Path) -> list[str]:
    """Return the lcov 2.0 command whose tracefile is a fixture's ``expected.info``."""
    return [
        "lcov",
        "--capture",
        "--directory",
        str(directory),
        "--gcov-tool",
        gcov_tool,
        "--rc",
        "branch_coverage=1",
        "--rc",
        "derive_function_end_line=0",
        "--ignore-errors",
        "source",
        "--config-file",
        str(config),
        "--output-file",
        str(output),
    ]


def llvm_wrapper(directory: Path, llvm_cov: str) -> Path:
    """Write a one-word script running ``<llvm_cov> gcov``, for lcov's ``--gcov-tool``."""
    directory.mkdir(parents=True, exist_ok=True)
    wrapper = directory / "llvm-gcov"
    wrapper.write_text(f'#!/bin/sh\nexec {llvm_cov} gcov "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


@dataclass(frozen=True)
class _Choice:
    form: str
    options: list[str]


# --- steps ----------------------------------------------------------------------------------


def _run(argv: Sequence[str], *, what: str, **kwargs: Any) -> subprocess.CompletedProcess:
    done = subprocess.run(list(argv), capture_output=True, check=False, **kwargs)  # noqa: S603
    if done.returncode != 0:
        raise RegenError(
            f"{what} failed (exit {done.returncode}): {' '.join(argv)}\n"
            f"{done.stderr.decode(errors='replace')}{done.stdout.decode(errors='replace')[-2000:]}"
        )
    return done


def _check_disk() -> None:
    free = shutil.disk_usage("/").free
    if free < MIN_FREE_BYTES:
        raise RegenError(
            f"only {free / 1024**3:.1f} GB free on /; need 2 GB before pulling an image"
        )


def _build_in_image(compiler: Compiler, home: Path) -> list[str]:
    out = home / "out"
    out.mkdir(parents=True)
    assert compiler.image is not None  # noqa: S101 — caller's branch
    _check_disk()
    _run(["docker", "pull", "-q", compiler.image], what="docker pull")
    try:
        cxx = f"CXX={compiler.cxx} " if compiler.cxx else ""
        script = (
            f"{compiler.setup} && mkdir -p /w && cp -r /sample /w/gcovfx && "
            f"CC={compiler.cc} {cxx}sh /w/gcovfx/build.sh /w/gcovfx >/dev/null && "
            'cp -r /w/gcovfx/build/obj /out/data && cp "$(command -v gcov)" /out/gcov && '
            f"chown -R {os.getuid()}:{os.getgid()} /out"
        )
        _run(
            [
                "docker",
                "run",
                "--rm",
                "-v",
                f"{SAMPLE}:/sample:ro",
                "-v",
                f"{out}:/out",
                compiler.image,
                "sh",
                "-c",
                script,
            ],
            what="docker build of the sample",
        )
    finally:
        subprocess.run(["docker", "rmi", "-f", compiler.image], capture_output=True, check=False)  # noqa: S603, S607
    (out / "data").rename(home / "data")
    (out / "gcov").rename(home / "gcov")
    out.rmdir()
    return [str(home / "gcov")]


def build_sample(cc: str, cxx: str | None, home: Path) -> Path:
    """Copy the sample into *home*, build and run it with *cc* (and *cxx*); return the copy.

    *cxx* may be a shell command prefix (clang++ with its ``--gcc-install-dir``);
    it is then wrapped in a one-word script, since ``build.sh`` runs ``$CXX`` as a word.
    """
    tree = home / "gcovfx"
    shutil.copytree(SAMPLE, tree, ignore=shutil.ignore_patterns("build"))
    env = {**os.environ, "CC": cc}
    env.pop("CXX", None)
    if cxx and " " in cxx:
        wrapper = home / "cxx"
        wrapper.write_text(f'#!/bin/sh\nexec {cxx} "$@"\n', encoding="utf-8")
        wrapper.chmod(0o755)
        env["CXX"] = str(wrapper)
    elif cxx:
        env["CXX"] = cxx
    _run(["sh", str(tree / "build.sh"), str(tree)], what="sample build", env=env)
    return tree


def _build_here(compiler: Compiler, home: Path) -> list[str]:
    tree = build_sample(compiler.cc, compiler.cxx, home)
    shutil.copytree(tree / "build" / "obj", home / "data")
    (tree / "src").rename(tree / "src.away")
    return list(compiler.gcov)


def _keep_only_coverage_files(data: Path) -> None:
    for path in data.rglob("*"):
        if path.is_file() and path.suffix not in (".gcda", ".gcno"):
            path.unlink()


def _run_name(data: Path, gcda: Path) -> str:
    return gcda.relative_to(data).with_suffix("").as_posix().replace("/", "__")


def _gcov_in_empty_dir(gcov: list[str], arguments: list[str], scratch: Path, raw: Path) -> dict:
    workdir = Path(tempfile.mkdtemp(dir=scratch))
    done = subprocess.run(  # noqa: S603
        [*gcov, *arguments],
        cwd=workdir,
        capture_output=True,
        check=False,
        env={**os.environ, "LC_ALL": "C"},
    )
    raw.mkdir(parents=True)
    outputs = sorted(p.name for p in workdir.iterdir())
    for name in outputs:
        shutil.move(str(workdir / name), raw / name)
    workdir.rmdir()
    (raw / "stdout.txt").write_bytes(done.stdout)
    (raw / "stderr.txt").write_bytes(done.stderr)
    return {"outputs": outputs, "returncode": done.returncode}


def _first_line(argv: list[str]) -> str:
    done = _run(argv, what="version probe", env={**os.environ, "LC_ALL": "C"})
    return next(line.strip() for line in done.stdout.decode().splitlines() if line.strip())


def _reference(data: Path, gcov_tool: str, output: Path, work: Path) -> subprocess.CompletedProcess:
    home = work / "home"
    home.mkdir(exist_ok=True)
    argv = reference_lcov_argv(data, gcov_tool, output, work / "empty.lcovrc")
    return _run(
        argv,
        what="lcov reference capture",
        cwd=output.parent,
        env={**os.environ, "HOME": str(home)},
    )


def generate(fixture_id: str, work: Path) -> dict:
    """Build one fixture into the checkout; return what was observed for the report."""
    compiler = COMPILERS[fixture_id]
    home = work / fixture_id
    if home.exists():
        shutil.rmtree(home)
    home.mkdir(parents=True)
    gcov = _build_in_image(compiler, home) if compiler.image else _build_here(compiler, home)
    data = home / "data"
    _keep_only_coverage_files(data)

    target = FIXTURES / fixture_id
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    help_text = subprocess.run(  # noqa: S603
        [*gcov, "--help"], capture_output=True, check=False, env={**os.environ, "LC_ALL": "C"}
    ).stdout.decode()
    (target / "help.txt").write_text(help_text, encoding="utf-8")
    caps = gcov_help_capabilities(help_text)
    choice = _Choice(choose_form(caps).value, form_argv(choose_form(caps), caps))
    if (choice.form, choice.options) != (compiler.form, compiler.options):
        raise RegenError(
            f"{fixture_id}: --help gives form {choice.form} options {choice.options}; "
            f"COMPILERS says {compiler.form} {compiler.options}"
        )

    scratch = home / "scratch"
    scratch.mkdir()
    gcdas = sorted(data.rglob("*.gcda"))
    runs = []
    for gcda in gcdas:
        raw_rel = f"raw/{_run_name(data, gcda)}"
        seen = _gcov_in_empty_dir(gcov, [*choice.options, str(gcda)], scratch, target / raw_rel)
        runs.append({"data": str(gcda), "raw": raw_rel, **seen})
    batch = None
    if choice.form == "json":
        batch = "raw/_batch"
        _gcov_in_empty_dir(gcov, [*choice.options, *map(str, gcdas)], scratch, target / batch)
    if choice.form == "text":
        for gcno in sorted(data.rglob("*.gcno")):
            note = target / "notes" / gcno.relative_to(data)
            note.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(gcno, note)

    gcov_tool = str(llvm_wrapper(home, gcov[0])) if gcov[1:] == ["gcov"] else gcov[0]
    (work / "empty.lcovrc").write_text("", encoding="utf-8")
    first = _reference(data, gcov_tool, target / "expected.info", work)
    stable = True
    if choice.form == "text":
        want = read_info(target / "expected.info")
        for repeat in range(1, REFERENCE_REPEATS):
            again = scratch / f"repeat-{repeat}.info"
            _reference(data, gcov_tool, again, work)
            stable = stable and read_info(again) == want

    found = {
        "id": fixture_id,
        "gcov_version": _first_line([*gcov, "--version"]),
        "form": choice.form,
        "options": choice.options,
        "languages": ["c", "c++"] if compiler.cxx else ["c"],
        "runs": runs,
        "batch": batch,
        "lcov": {
            "version": _first_line(["lcov", "--version"]),
            "argv": reference_lcov_argv(
                data, gcov_tool, Path("expected.info"), work / "empty.lcovrc"
            ),
            "block_order_stable": stable,
        },
    }
    (target / "manifest.json").write_text(json.dumps(found, indent=2) + "\n", encoding="utf-8")
    shutil.rmtree(home)
    return {
        "lcov_stderr": first.stderr.decode(errors="replace"),
        "returncodes": [r["returncode"] for r in runs],
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Regenerate every fixture, or only the ``--only`` ones."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--work", type=Path, default=DEFAULT_WORK)
    parser.add_argument("--only", action="append", choices=sorted(COMPILERS))
    args = parser.parse_args(argv)
    args.work.mkdir(parents=True, exist_ok=True)
    for fixture_id in args.only or list(COMPILERS):
        try:
            seen = generate(fixture_id, args.work)
        except RegenError as error:
            print(f"{fixture_id}: {error}", file=sys.stderr)
            return 1
        print(f"{fixture_id}: gcov exit statuses {seen['returncodes']}")
        print(f"{fixture_id}: lcov stderr:\n{seen['lcov_stderr']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
