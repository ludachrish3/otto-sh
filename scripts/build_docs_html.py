"""Build the HTML documentation site: the one place the strict Sphinx command is spelled.

``make docs-html``, the nox ``docs`` session (CI's docs job), the release
workflow's docs tarball and Read the Docs all run this script, so a change to
the build reaches all four and none builds a different site
(``tests/unit/docs/test_docs_build_jobs.py`` fails on a second spelling).

The command is a clean, strict, parallel build:

- ``-E`` (a fresh environment) and ``-a`` (write every page), so incremental
  state can neither hide a warning nor invent one. ``-a`` rewrites every page
  but deletes none, so the output tree is removed first: a page a moved or
  deleted source left behind would be read by the checks that walk the built
  site (``scripts/check_docs_api_marks.py``).
- ``-W``: a warning fails the build.
- ``-j``: Sphinx reads the documents in that many processes and writes the
  pages in one fewer, beside the process that resolves them. The built site is
  byte for byte the same at 1 and at 2: every extension ``docs/conf.py`` loads
  declares itself safe to read and write in parallel, and ``conf.py``'s own
  hooks keep nothing on the environment. Under ``-W`` an extension added
  without the declaration fails the build, since Sphinx warns and reads serially.

The job count is decided here, once (:func:`jobs_for`).
"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from scripts.gate_stamp_common import nproc  # noqa: E402 -- path set up above

#: Where the site is built unless ``--out`` says otherwise (Read the Docs does).
OUTPUT = REPO_ROOT / "docs" / "_build" / "html"
#: How many Sphinx processes a build gets by default. Two is the count the
#: serial and parallel sites were compared at, and the most a machine that also
#: runs gates should give one docs build. GitHub's standard Linux runners have
#: 4 CPUs for a public repository; Read the Docs does not document how many a
#: build gets, which is why :func:`jobs_for` asks the machine.
DEFAULT_JOBS = 2


#: How many CPUs this process may run on: the gate scripts' own count, so the
#: docs build and the lanes read one affinity mask the same way.
available_cpus = nproc


def jobs_for(requested: "int | None", *, cpus: int) -> int:
    """Return the job count of a build: *requested*, or the default the machine can use.

    With no count requested a build gets :data:`DEFAULT_JOBS` processes, or one
    on a machine with a single CPU, where a second process only adds its own
    startup. A requested count is the caller's decision and is never changed.
    """
    if requested is not None:
        return requested
    return max(1, min(DEFAULT_JOBS, cpus))


def command(out: Path, jobs: int) -> "list[str]":
    """Return the Sphinx command that builds the site into *out* with *jobs* processes.

    ``python -m sphinx`` is ``sphinx-build`` under the interpreter that runs
    this script, so the build uses the environment its caller chose (``uv run``,
    a nox session) with nothing looked up on ``PATH``.
    """
    return [
        sys.executable,
        "-m",
        "sphinx",
        "-E",
        "-a",
        "-W",
        "-j",
        str(jobs),
        "-b",
        "html",
        "docs/",
        str(out),
    ]


def output_refusal(out: Path) -> "str | None":
    """Return why the resolved *out* may not be removed and rebuilt, or ``None`` when it may.

    The build removes its output tree first, so a tree that holds the repository
    or any file git tracks (``docs/api``, ``src``) is refused. A directory in the
    repository that holds no tracked file is build output: ``docs/_build/html``,
    or Read the Docs' ``_readthedocs/html`` inside its checkout. When git cannot
    say what a directory in the repository holds, it is refused.
    """
    if out == REPO_ROOT or out in REPO_ROOT.parents:
        return "holds the repository"
    if not out.is_relative_to(REPO_ROOT):
        return None
    listed = subprocess.run(  # noqa: S603 -- fixed git arguments
        ["git", "-C", str(REPO_ROOT), "ls-files", "-z", "--", str(out)],  # noqa: S607
        capture_output=True,
        check=False,
    )
    if listed.returncode != 0:
        return "is in the repository, and git cannot say which files it holds"
    if listed.stdout:
        return "holds files git tracks"
    return None


def _jobs_argument(text: str) -> int:
    jobs = int(text)
    if jobs < 1:
        raise argparse.ArgumentTypeError(f"--jobs takes a count of 1 or more, not {text}")
    return jobs


def main(argv: "list[str]") -> int:
    """Remove the output tree, build the site, and return Sphinx's exit code."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", type=Path, default=OUTPUT, help="the directory to build into")
    parser.add_argument(
        "--jobs",
        type=_jobs_argument,
        default=None,
        help=f"Sphinx processes (default {DEFAULT_JOBS}, or 1 on a single-CPU machine)",
    )
    args = parser.parse_args(argv)
    out = args.out.resolve()
    refusal = output_refusal(out)
    if refusal:
        parser.error(f"--out {out} {refusal}; the build removes its output tree first")
    shutil.rmtree(out, ignore_errors=True)
    build = command(out, jobs_for(args.jobs, cpus=available_cpus()))
    print(f"docs html: {' '.join(build[1:])}", flush=True)
    return subprocess.run(build, cwd=REPO_ROOT, check=False).returncode  # noqa: S603 -- this interpreter, fixed arguments


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
