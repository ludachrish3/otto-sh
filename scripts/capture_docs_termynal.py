#!/usr/bin/env python3
"""Generate the docs' termynal terminal blocks from the real CLI at build time.

Like the GUI media (``capture_docs_media.py``), everything under
``docs/_static/generated/termynal/`` is a product of the build, never
committed: docs/conf.py runs this script on every Sphinx build, so the help
text and completion candidates shown in the docs are captured from the
*current* CLI and can never drift from it.

How it works: ``otto init --all`` scaffolds a small demo project into a temp
directory (the same scaffold a new user gets), and every capture runs against
it — ``otto <command> --help`` for the per-command pages, and typer's
completion protocol (``_OTTO_COMPLETE=complete_bash`` + ``COMP_WORDS``) for
the tab-completion showcases, so the candidates come from otto's real
registries and completion cache, not hand-written examples. The lab
inspection captures (``otto lab list``, ``otto lab show``, ``otto host <id>
describe``) run instead against a copy of the committed example project
``docs/examples/lab-inspection``, whose lab has a host behind two hops, a
console host and a container: none of those commands contacts a host, so
they need no lab machines. Output is one
HTML snippet per capture, included by the docs via ``{raw} html :file:``
and animated client-side by the vendored ``docs/_static/termynal.js``.

Modes — ``--mode`` flag, or the ``OTTO_DOCS_MEDIA`` env var (shared with the
GUI media pipeline): ``auto`` regenerates only when the stamp says the inputs
changed; ``force`` always regenerates; ``placeholder`` writes minimal static
blocks without running the CLI.
"""

import argparse
import hashlib
import html
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

from otto.cli.builtin_commands import builtin_command_names
from otto.config.env import without_otto_env
from otto.subcache import BUILD_TIMEOUT_ENV_VAR

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from scripts.docs_display_env import DISPLAY_ENV  # noqa: E402 -- path set up above

OUT_DIR = REPO_ROOT / "docs" / "_static" / "generated" / "termynal"
_BUILD_TIMEOUT_SECONDS = 120
"""How long a captured TAB waits for its sub-caches' first build (``_complete``)."""
STAMP = OUT_DIR / ".stamp"

# Help text and completion candidates can come from anywhere in the package
# (verb docstrings live on host classes, help strings on CLI modules, the
# scaffold templates in otto/init/templates.py), so the stamp covers all of src/otto.
# The render width and colour are the docs captures' shared table (DISPLAY_ENV).
LAB_EXAMPLE = REPO_ROOT / "docs" / "examples" / "lab-inspection"
_STAMP_INPUTS = [
    Path(__file__).resolve(),
    REPO_ROOT / "scripts" / "docs_display_env.py",
    REPO_ROOT / "src" / "otto",
    LAB_EXAMPLE,
]

# The seventeen first-party commands, in the order `otto --help` lists them:
# the registry's own, by origin, which is the one place that list is decided.
# Each command page embeds its own --help.
COMMANDS = builtin_command_names()

# Tab-completion showcases: snippet name -> the COMP_WORDS line completed.
# Every candidate list is served by otto's real completion machinery — the
# registries (instructions, term backends), the test names the completion
# cache parses from the project's test files, the class-scoped host verb menu,
# and the host-id sources.
COMPLETIONS = {
    "host-ids": "otto host ",
    "host-verbs": "otto host example-device ",
    "term-backends": "otto host example-device --term ",
    "instructions": "otto run ",
    "lab-names": "otto --lab ",
    "test-names": "otto test ",
}

# Lab inspection captures: snippet name -> the otto argv, run against the
# example project LAB_EXAMPLE. `show` at depth 1 and 2 are shown side by side,
# and `describe` at depth 1 and in full, so each pair holds the same lab.
LAB_CAPTURES = {
    "lab-list": ["lab", "list"],
    "lab-show-depth-1": ["lab", "show", "tour", "--depth", "1"],
    "lab-show-depth-2": ["lab", "show", "tour", "--depth", "2"],
    "lab-show-graph": ["lab", "show", "tour", "--graph"],
    "host-describe-depth-1": ["-l", "tour", "host", "dut", "describe", "--depth", "1"],
    "host-describe": ["-l", "tour", "host", "dut", "describe"],
}

_PLACEHOLDER_LINE = "(placeholder — build once with Chromium/CLI available for real output)"


def _artifact_names() -> list[str]:
    helps = ["help-otto.html"] + [f"help-{c}.html" for c in COMMANDS]
    completes = [f"complete-{name}.html" for name in COMPLETIONS]
    labs = [f"{name}.html" for name in LAB_CAPTURES]
    return helps + completes + labs


def _input_digest() -> str:
    h = hashlib.sha256()
    for root in _STAMP_INPUTS:
        files = sorted(p for p in root.rglob("*") if p.is_file()) if root.is_dir() else [root]
        for f in files:
            if "__pycache__" in f.parts:
                continue
            h.update(str(f.relative_to(REPO_ROOT)).encode())
            h.update(f.read_bytes())
    return h.hexdigest()


def _is_fresh(digest: str) -> bool:
    if not all((OUT_DIR / name).exists() for name in _artifact_names()):
        return False
    return STAMP.exists() and STAMP.read_text().strip() == digest


def _snippet(input_line: str, output_lines: list[str]) -> str:
    """One termynal container: a typed input line, then the captured output."""
    spans = [f'  <span data-ty="input">{html.escape(input_line)}</span>']
    for line in output_lines:
        text = html.escape(line.rstrip())
        spans.append(f"  <span data-ty>{text}</span>" if text else "  <span data-ty></span>")
    body = "\n".join(spans)
    return f'<div data-termynal data-ty-typeDelay="25" data-ty-lineDelay="35">\n{body}\n</div>\n'


def _write_placeholders() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name in _artifact_names():
        (OUT_DIR / name).write_text(_snippet("otto", [_PLACEHOLDER_LINE]))
    STAMP.unlink(missing_ok=True)  # placeholders are never "fresh"
    print("docs termynal: wrote PLACEHOLDERS (CLI not run) — blocks are degraded", flush=True)


def _otto_env(demo: Path) -> dict[str, str]:
    """Build a clean environment rooted at the demo project, with deterministic width.

    The width and colour are the docs captures' own (``DISPLAY_ENV``), so a
    termynal block and a command capture render alike. The machine's own
    settings survive the strip (:func:`otto.config.env.machine_env_vars`):
    they change no output, only how long a slow machine's shells may take.
    """
    env = without_otto_env(os.environ)
    env.update(
        OTTOPATH=str(demo),
        # A private user-level home beside the demo project, so the completion
        # cache each capture writes dies with the TemporaryDirectory instead
        # of leaving a workspace in the real ~/.otto on every docs build.
        OTTO_HOME=str(demo.parent / ".otto-home"),
        **DISPLAY_ENV,
    )
    return env


def _run_otto(args: list[str], demo: Path, *, no_project: bool = False, **env_extra: str) -> str:
    otto_bin = Path(sys.executable).parent / "otto"  # console script; runs entry()
    env = _otto_env(demo)
    if no_project:  # `otto init` runs before the demo project exists to be discovered
        env.pop("OTTOPATH", None)
    env.update(env_extra)
    proc = subprocess.run(  # noqa: S603 — venv otto binary + fixed argv, no shell
        [str(otto_bin), *args],
        env=env,
        cwd=demo,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(
            f"docs termynal: `otto {' '.join(args)}` exited {proc.returncode}:\n{proc.stderr}"
        )
    return proc.stdout


def _complete(words: str, demo: Path) -> list[str]:
    """Candidates for pressing TAB after *words*, via typer's completion protocol."""
    otto_bin = Path(sys.executable).parent / "otto"
    env = _otto_env(demo)
    env.update(
        _OTTO_COMPLETE="complete_bash",
        COMP_WORDS=words,
        COMP_CWORD=str(len(words.split()) + (1 if words.endswith(" ") else 0)),
        # A TAB on a cold home waits for its sub-caches' first build only a
        # couple of seconds (otto.subcache.FIRST_BUILD_DEADLINE_SECONDS), then
        # answers with what is there; the capture shows the built answer, so
        # it waits for the build whatever the machine's load.
        **{BUILD_TIMEOUT_ENV_VAR: str(_BUILD_TIMEOUT_SECONDS)},
    )
    proc = subprocess.run(  # noqa: S603 — venv otto binary, fixed argv, no shell
        [str(otto_bin)], env=env, cwd=demo, capture_output=True, text=True, timeout=120, check=False
    )
    candidates = [line for line in proc.stdout.splitlines() if line.strip()]
    if not candidates:
        raise SystemExit(
            f"docs termynal: completion for {words!r} returned no candidates — "
            "did the demo scaffold or the completion machinery change?"
        )
    return candidates


def _capture(demo: Path) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    help_targets = {"help-otto.html": []} | {f"help-{c}.html": [c] for c in COMMANDS}
    for name, cmd in help_targets.items():
        out = _run_otto([*cmd, "--help"], demo)
        input_line = " ".join(["otto", *cmd, "--help"])
        (OUT_DIR / name).write_text(_snippet(input_line, out.strip("\n").splitlines()))

    for name, words in COMPLETIONS.items():
        candidates = sorted(_complete(words, demo))
        # Render the way bash presents it: the prompt with TAB-TAB, the
        # candidate columns (wrapped at the 100-col terminal width), then the
        # prompt again awaiting more input.
        shown = textwrap.wrap("  ".join(candidates), width=98) or [""]
        (OUT_DIR / f"complete-{name}.html").write_text(
            _snippet(f"{words}<TAB><TAB>", [*shown, "", f"$ {words}"])
        )


def _capture_lab(project: Path) -> None:
    """Capture the lab inspection commands against *project*, a copy of LAB_EXAMPLE."""
    for name, argv in LAB_CAPTURES.items():
        out = _run_otto(argv, project)
        (OUT_DIR / f"{name}.html").write_text(
            _snippet(" ".join(["otto", *argv]), out.rstrip().strip("\n").splitlines())
        )


def main() -> None:
    """Resolve the mode, scaffold the demo project, and capture (or skip)."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=["auto", "force", "placeholder"],
        default=os.environ.get("OTTO_DOCS_MEDIA", "auto"),
        help="auto: regenerate when stale; force: always; placeholder: no CLI run",
    )
    mode = parser.parse_args().mode

    if mode == "placeholder":
        _write_placeholders()
        return

    digest = _input_digest()
    if mode == "auto" and _is_fresh(digest):
        print("docs termynal: up to date (stamp matches) — skipping capture", flush=True)
        return

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="otto-docs-demo-") as tmp:
        demo = Path(tmp) / "acme"
        demo.mkdir()
        _run_otto(["init", "--all", "--path", str(demo), "--name", "acme"], demo, no_project=True)
        _capture(demo)
        lab_project = Path(tmp) / LAB_EXAMPLE.name
        shutil.copytree(LAB_EXAMPLE, lab_project)
        _capture_lab(lab_project)
    STAMP.write_text(digest + "\n")
    count = len(_artifact_names())
    print(
        f"docs termynal: captured {count} terminal blocks in {time.monotonic() - started:.1f}s",
        flush=True,
    )


if __name__ == "__main__":
    main()
