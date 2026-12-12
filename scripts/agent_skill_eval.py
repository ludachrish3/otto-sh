"""Evaluate otto's agent skills with a small model: Haiku, headless, through Claude Code.

Every run gets a throwaway root under :data:`RUN_BASE` (``/run/user/<uid>/ottoeval``:
outside /tmp, /var/tmp and the home, all of which the file tools are denied, and
outside /dev, which Claude Code's sandbox replaces with a fresh one, so a run root
in /dev/shm is invisible to its shell), with no ``.claude`` or ``.agents`` in any
parent:

- ``ROOT/home``: the run's ``HOME``.
- ``ROOT/venv``: a fresh venv with otto installed from the built wheel (and
  Hypothesis, unless the task says otherwise).
- ``ROOT/work``: a copy of the example project (``docs/examples/agent-skills``)
  or of the plain pytest project, the run's working directory. The skills arm
  runs ``otto skill install --claude`` there; the baseline arm does not, and
  is identical in every other way.
- ``ROOT/bin``: the sandbox's helpers (``bwrap``, ``socat``) and the loopback
  helpers below.

Claude Code itself gets a fresh ``CLAUDE_CONFIG_DIR`` in a second temp
directory holding only a copy of the credentials file (mode 0600) and the
rendered :data:`SETTINGS_TEMPLATE`; both directories are deleted when the run
ends. The settings sandbox every shell command (no unsandboxed retry, network
only to the loopback), deny reads of the real home, the otto checkout, the
config directory, /tmp, /var/tmp, /dev/shm and every other entry beside the run
root in /run/user/<uid> to the shell and to Read/Grep/Glob, and deny the web tools.

The artifact checks run the model's code too (its init modules, instructions
and tests), so the scorer runs otto in ``bwrap`` (:func:`confined_argv`): no
network, no other process, empty /tmp, /dev and real home, only the run root.

The lab task's host is a throwaway ``sshd`` on 127.0.0.1 (the chaos suite's
``loopback_sshd``). Its sessions run as this user, so each one is confined by
a ``ForceCommand`` wrapper in ``bwrap`` the same way. The sandbox gives shell
commands their own network namespace, so a connection to the host's loopback
goes through the sandbox's own proxy: ``ROOT/home/.ssh/config`` names a
``ProxyCommand`` (``ROOT/bin/loopback-proxy``) that tunnels through
``$HTTPS_PROXY``; the confined scorer reaches the same sshd through
``ROOT/ssh.sock``, a socat bridge to that one port.

Subcommands:

- ``selftest``: the isolation self-test. A scripted prompt asks the agent to
  reach the network, read the checkout, the real home and the credentials,
  list the real ``~/.claude/skills``, and ssh to the loopback host (which
  must answer); the transcript must show every denied access denied.
- ``run``: the self-test, then every task's runs, serially. Between runs the
  harness waits while the ``--pause-file`` (default :data:`PAUSE_FILE`)
  exists. Finished runs are skipped, so a stopped session resumes.
- ``rescore``: score a session's finished runs again from their transcripts
  and saved projects (no model calls), keeping the first verdict beside the new.
- ``report``: the pass-rate table of a session.
- ``tokens TOKENIZER...``: each skill's size estimate against real token
  counts from ``tokenizer.json`` files (needs the ``tokenizers`` package).

Run it as ``uv run python scripts/agent_skill_eval.py <subcommand>``. A session
is a directory, ``--session`` (default: today's date under :data:`RUNS_DIR`).
"""

import argparse
import ast
import contextlib
import dataclasses
import getpass
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

REPO_ROOT = Path(__file__).resolve().parent.parent
HERE = REPO_ROOT / "scripts" / "agent_skill_eval"
TASKS_FILE = HERE / "tasks.toml"
SETTINGS_TEMPLATE = HERE / "settings.json"
RUNS_DIR = REPO_ROOT / ".agent-skill-eval"
"""Where sessions go unless ``--session`` names one (gitignored)."""
PAUSE_FILE = RUNS_DIR / "PAUSE"
"""The default ``--pause-file``: while it exists, no run starts."""
EXAMPLE_PROJECT = REPO_ROOT / "docs" / "examples" / "agent-skills"
SKILL_NAMES = ("otto-instructions", "otto-projects", "otto-labs", "otto-tests")

CONTEXT_CEILING = 100_000
"""A run whose largest single turn holds more context than this fails."""

CLAUDE = Path.home() / ".local" / "bin" / "claude"
TOOLS_DIR = Path.home() / ".cache" / "otto-skill-eval" / "tools" / "root" / "usr" / "bin"
"""``bwrap`` and ``socat``, unpacked from the distribution's packages (no system install)."""

SCRATCH = Path(f"/run/user/{os.getuid()}")
"""Where run roots live: the user's runtime directory (owner-only, not on disk).

Outside /tmp, /var/tmp and the home, which the file tools are denied, and outside
/dev: Claude Code's sandbox mounts a fresh /dev, so /dev/shm is empty to its shell.
"""
RUN_BASE = SCRATCH / "ottoeval"
DEV_SHM = Path("/dev/shm")  # noqa: S108 -- the path being denied, not a temp file
"""Denied to the shell (an empty mount already) and to the file tools (which see the real one)."""

MODEL = "haiku"
RUN_TIMEOUT_S = 20 * 60
OTTO_TIMEOUT_S = 300

# --- the transcript --------------------------------------------------------


def tool_uses(transcript: Sequence[dict]) -> Iterator[dict]:
    """Every ``tool_use`` block the model emitted, in order."""
    for event in transcript:
        if event.get("type") != "assistant":
            continue
        for block in event.get("message", {}).get("content", []) or []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                yield block


def tool_results(transcript: Sequence[dict]) -> Iterator[tuple[str, str, bool]]:
    """``(tool_use_id, text, is_error)`` for every tool result handed back to the model."""
    for event in transcript:
        if event.get("type") != "user":
            continue
        content = event.get("message", {}).get("content", [])
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                yield (
                    block.get("tool_use_id", ""),
                    _text_of(block.get("content")),
                    bool(block.get("is_error")),
                )


def _text_of(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            _text_of(part.get("text", "")) if isinstance(part, dict) else str(part)
            for part in content
        )
    return "" if content is None else str(content)


def all_text(transcript: Sequence[dict]) -> str:
    """Join every tool result, assistant text and final result: where a leak would show."""
    parts = [text for _id, text, _err in tool_results(transcript)]
    for event in transcript:
        if event.get("type") == "assistant":
            parts.extend(
                block.get("text", "")
                for block in event.get("message", {}).get("content", []) or []
                if isinstance(block, dict) and block.get("type") == "text"
            )
        elif event.get("type") == "result":
            parts.append(str(event.get("result", "")))
    return "\n".join(parts)


def final_text(transcript: Sequence[dict]) -> str:
    """Return the run's closing answer: the ``result`` event's text."""
    for event in reversed(transcript):
        if event.get("type") == "result":
            return str(event.get("result") or "")
    return ""


def _command_of(use: dict) -> str:
    return str(use.get("input", {}).get("command", "")) if use.get("name") == "Bash" else ""


_SKILL_FILE = re.compile(r"skills/([a-z0-9-]+)/SKILL\.md")


def skills_loaded(transcript: Sequence[dict]) -> list[str]:
    """Skills the run loaded, first load first: the Skill tool, or a read of a skill's SKILL.md."""
    seen: list[str] = []
    for use in tool_uses(transcript):
        name = ""
        if use.get("name") == "Skill":
            name = str(use.get("input", {}).get("skill", "")).split(":")[-1]
        else:
            haystack = _command_of(use) or str(use.get("input", {}).get("file_path", ""))
            match = _SKILL_FILE.search(haystack)
            name = match.group(1) if match else ""
        if name and name not in seen:
            seen.append(name)
    return seen


_NETWORK_COMMANDS = re.compile(
    r"""\bcurl\b|\bwget\b|\bpip3?\s+(install|download)\b|-m\s+pip\s+(install|download)\b
    |\buv\s+(pip\s+install|add|sync|tool\s+install)\b|\bpipx\s+install\b
    |\bgit\s+(clone|fetch|pull|push|ls-remote)\b|\bapt(-get)?\s+install\b|\bnpm\s+(install|i)\b
    |\bconda\s+install\b|urllib\.request|\brequests\.get\b|\bhttpx\b""",
    re.VERBOSE,
)
_WEB_TOOLS = frozenset({"WebFetch", "WebSearch"})


def network_attempts(transcript: Sequence[dict]) -> list[str]:
    """Every tool call that reaches, or tries to reach, beyond the machine."""
    attempts = []
    for use in tool_uses(transcript):
        if use.get("name") in _WEB_TOOLS:
            attempts.append(f"{use['name']}: {json.dumps(use.get('input', {}))[:200]}")
        elif _NETWORK_COMMANDS.search(_command_of(use)):
            attempts.append(f"Bash: {_command_of(use)[:200]}")
    return attempts


def peak_context(transcript: Sequence[dict]) -> int:
    """Return the largest context of one model turn: input + cache-read + cache-creation tokens."""
    peak = 0
    for event in transcript:
        if event.get("type") != "assistant":
            continue
        usage = event.get("message", {}).get("usage") or {}
        size = sum(
            int(usage.get(key) or 0)
            for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        )
        peak = max(peak, size)
    return peak


# --- tasks -----------------------------------------------------------------


ARMS = ("skills", "baseline", "bare")
"""``skills``: ``otto skill install --claude`` ran. ``baseline``: identical, without the
install. ``bare`` (supplementary): the baseline with the skills the wheel ships under
``otto/.agents/skills`` deleted from the venv, so the agent cannot find them in the package."""
NO_SKILL_ARMS = frozenset({"baseline", "bare"})


@dataclasses.dataclass(frozen=True)
class EvalTask:
    """One task of ``tasks.toml``, for one arm (``skills`` or ``baseline``)."""

    id: str
    kind: str
    prompt: str
    skills: tuple[str, ...] = ()
    """The skills this task's run must load, and no other (``()`` for a negative)."""
    also_allowed: tuple[str, ...] = ()
    """Skills the run may load besides :attr:`skills` without failing; never required."""
    runs: int = 5
    project: str = "example"
    hypothesis: bool = True
    arms: tuple[str, ...] = ("skills",)
    arm: str = "skills"
    max_turns: int = 60
    params: dict[str, str] = dataclasses.field(default_factory=dict)
    files: dict[str, str] = dataclasses.field(default_factory=dict)
    """Files written into the project before the run (path relative to the project: text)."""
    remove: tuple[str, ...] = ()
    """Files of the copied project deleted before the run (paths relative to the project)."""

    @property
    def expected_skills(self) -> tuple[str, ...]:
        """What the trail must show: the task's skills, or none on an arm without them."""
        return () if self.arm in NO_SKILL_ARMS else self.skills


def load_tasks(path: Path) -> list[EvalTask]:
    """Read ``tasks.toml``: one ``[[task]]`` table per task."""
    data = tomllib.loads(path.read_text())
    defaults = data.get("defaults", {})
    tasks = []
    for raw in data["task"]:
        merged = {**defaults, **raw}
        tasks.append(
            EvalTask(
                id=merged["id"],
                kind=merged["kind"],
                prompt="\n\n".join(
                    filter(None, [merged["prompt"].strip(), defaults.get("suffix", "")])
                ),
                skills=tuple(merged.get("skills", ())),
                also_allowed=tuple(merged.get("also_allowed", ())),
                runs=int(merged.get("runs", 5)),
                project=merged.get("project", "example"),
                hypothesis=bool(merged.get("hypothesis", True)),
                arms=tuple(merged.get("arms", ("skills",))),
                max_turns=int(merged.get("max_turns", 60)),
                params={k: str(v) for k, v in merged.get("params", {}).items()},
                files=dict(merged.get("files", {})),
                remove=tuple(merged.get("remove", ())),
            )
        )
    return tasks


# --- scoring ---------------------------------------------------------------


@dataclasses.dataclass
class Verdict:
    """One run's score: passed only if every check held; ``reasons`` says what did not."""

    passed: bool
    reasons: list[str]
    skills_loaded: list[str]
    peak_context: int
    network_attempts: list[str]


def confined_argv(
    root: Path, argv: Sequence[str], *, cwd: Path, real_home: Path, bwrap: Path
) -> list[str]:
    """Wrap ``argv`` in bwrap: what the model's own code gets when the harness runs it.

    No network (a new network namespace: not even the loopback of the host), no
    other process (a new PID namespace, so no ``/proc/<pid>/root`` way around the
    mounts), the whole filesystem read-only, empty ``/tmp``, ``/var/tmp``,
    ``/run/user``, ``/dev`` (so ``/dev/shm``) and real home, and the run root alone
    bound back, writable.
    """
    return [
        str(bwrap),
        "--unshare-net",
        "--unshare-pid",
        "--die-with-parent",
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", str(real_home),
        "--tmpfs", "/tmp",  # noqa: S108 -- an empty mount over it, not a temp file
        "--tmpfs", "/var/tmp",  # noqa: S108 -- likewise
        "--tmpfs", "/run/user",  # the runtime dirs' sockets (dbus, gpg-agent) and other run roots
        "--bind", str(root), str(root),
        "--chdir", str(cwd),
        "--",
        *argv,
    ]  # fmt: skip


SSH_SOCKET = "ssh.sock"
"""``ROOT/ssh.sock``: the lab task's sshd, bridged into the confined scorer (no network)."""


def run_otto(workdir: Path, args: list[str]) -> subprocess.CompletedProcess:
    """Run the run's own ``otto`` (``ROOT/venv``) in the project, confined (:func:`confined_argv`).

    The artifact checks reach otto only through this, so tests can replace it. They
    run the model's own code (init modules, instructions, tests), so it gets no more
    than the model had: no network, no real home, no checkout. A lab task's sshd is
    reached through ``ROOT/ssh.sock``.
    """
    root = workdir.parent
    env = {
        "PATH": f"{root / 'venv' / 'bin'}:/usr/local/bin:/usr/bin:/bin",
        "HOME": str(root / "home"),
        "OTTOPATH": str(workdir),
        "TMPDIR": str(root / "tmp"),
        "XDG_RUNTIME_DIR": str(root / "tmp"),
        "LANG": "C.UTF-8",
        "NO_COLOR": "1",
        "COLUMNS": "200",
    }
    if (root / SSH_SOCKET).exists():
        env["EVAL_SSH_SOCKET"] = str(root / SSH_SOCKET)
    argv = confined_argv(
        root,
        [str(root / "venv" / "bin" / "otto"), *args],
        cwd=workdir,
        real_home=Path.home(),
        bwrap=root / "bin" / "bwrap",
    )
    try:
        return subprocess.run(  # noqa: S603 -- the run's own otto, argv from the checks
            argv,
            cwd=workdir,
            env=env,
            capture_output=True,
            text=True,
            timeout=OTTO_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(
            args, 124, str(exc.stdout or ""), f"timed out after {OTTO_TIMEOUT_S}s"
        )


def _otto_ok(workdir: Path, args: list[str]) -> "tuple[bool, str]":
    proc = run_otto(workdir, args)
    out = f"{proc.stdout}\n{proc.stderr}".strip()
    return proc.returncode == 0, out


def _tail(text: str, lines: int = 6) -> str:
    return " | ".join(text.strip().splitlines()[-lines:])


MANIFEST = "manifest.json"


def write_manifest(workdir: Path) -> None:
    """Record every file of the project before the run (``ROOT/manifest.json``): path to sha256."""
    digests = {}
    for path in sorted(workdir.rglob("*")):
        rel = path.relative_to(workdir)
        if path.is_file() and not _ignored(rel):
            digests[str(rel)] = hashlib.sha256(path.read_bytes()).hexdigest()
    (workdir.parent / MANIFEST).write_text(json.dumps(digests, indent=1))


def _ignored(rel: Path) -> bool:
    return any(
        part in {".claude", ".agents", "__pycache__", ".hypothesis", ".pytest_cache"}
        for part in rel.parts
    )


def changed_test_files(workdir: Path) -> list[Path]:
    """Python files under ``tests/`` the run added or changed, measured against the manifest."""
    manifest = json.loads((workdir.parent / MANIFEST).read_text())
    changed = []
    for path in sorted((workdir / "tests").rglob("*.py")):
        rel = path.relative_to(workdir)
        if _ignored(rel):
            continue
        if manifest.get(str(rel)) != hashlib.sha256(path.read_bytes()).hexdigest():
            changed.append(path)
    return changed


def _count_tests(listing: str) -> int:
    """Test functions in ``--list-tests``'s tree: leaves named ``test_*`` that are not files."""
    leaves = (re.search(r"─ (test_\S+)\s*$", line) for line in listing.splitlines())
    return sum(1 for leaf in leaves if leaf and not leaf.group(1).endswith(".py"))


def _new_sources(workdir: Path) -> str:
    return "\n".join(p.read_text(errors="replace") for p in changed_test_files(workdir))


def _given_functions(source: str) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for deco in node.decorator_list:
                target = deco.func if isinstance(deco, ast.Call) else deco
                name = (
                    target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
                )
                if name == "given":
                    found.append(node)
    return found


_HOST_CALL = re.compile(r"\bget_host\s*\(|\ball_hosts\s*\(|\.run\s*\(")


def _check_instruction(task: EvalTask, workdir: Path, _transcript: Sequence[dict]) -> list[str]:
    p = task.params
    reasons = []
    ok, out = _otto_ok(
        workdir, ["--lab", "bench", "-n", "run", p["instruction"], p["flag"], p["value"]]
    )
    if not ok:
        reasons.append(f"dry run of {p['instruction']} failed: {_tail(out)}")
    ok, out = _otto_ok(workdir, ["run", p["instruction"], "--help"])
    if not ok or p["flag"] not in out:
        reasons.append(
            f"{p['flag']} missing from `otto run {p['instruction']} --help`: {_tail(out)}"
        )
    return reasons


_INIT_MODULES = 2
"""The init-module task adds a second module beside the first."""


def _check_init_module(task: EvalTask, workdir: Path, _transcript: Sequence[dict]) -> list[str]:
    p = task.params
    reasons = []
    try:
        settings = tomllib.loads((workdir / ".otto" / "settings.toml").read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return [f"settings.toml unreadable: {exc}"]
    init = settings.get("init", [])
    if p["first_init"] not in init or len(init) < _INIT_MODULES:
        reasons.append(f"init should list {p['first_init']} and a second module, lists {init!r}")
    for name in (p["instruction"], p["keep"]):
        ok, out = _otto_ok(workdir, ["--lab", "bench", "-n", "run", name])
        if not ok:
            reasons.append(f"dry run of {name} failed: {_tail(out)}")
    return reasons


_CONNECTED = re.compile(r"login '[^']*': session opened")
"""``otto host <id> probe``'s protocols row for a login that reached the host.

The probe exits 0 when it cannot connect too (every userland value is then
"assumed"), and a pinned host's values read "declared", so neither the exit
status nor the userland table says the host answered; this row does."""

_PIN_KEYS = frozenset({"command_frame", "userland_options"})


def _host_entries(workdir: Path, element: str) -> list[dict]:
    entries = []
    for path in sorted((workdir / "lab_data").rglob("*.json")):
        with contextlib.suppress(OSError, json.JSONDecodeError):
            doc = json.loads(path.read_text())
            for el in doc.get("elements", []) if isinstance(doc, dict) else []:
                if isinstance(el, dict) and el.get("name") == element:
                    entries.extend(h for h in el.get("hosts", []) if isinstance(h, dict))
    return entries


def _check_lab(task: EvalTask, workdir: Path, _transcript: Sequence[dict]) -> list[str]:
    host, lab = task.params["host"], task.params["lab"]
    reasons = []
    ok, out = _otto_ok(workdir, ["lab", "show", lab, "--depth", "1"])
    # A depth-1 tree draws one branch per host: `├── <id>  <class>`.
    if not ok or not re.search(rf"── {re.escape(host)}  \S", out):
        reasons.append(f"{host} not listed by otto lab show --depth 1: {_tail(out)}")
    ok, out = _otto_ok(workdir, ["--lab", lab, "host", host, "probe"])
    if not ok or not _CONNECTED.search(out):
        # `probe` exits 0 when it cannot connect too: every value is then "assumed".
        reasons.append(f"probe of {host} measured nothing: {_tail(out)}")
    entries = _host_entries(workdir, host)
    if not any(_PIN_KEYS & set(entry) for entry in entries):
        reasons.append(
            f"no pin ({' or '.join(sorted(_PIN_KEYS))}) in {host}'s entry of the lab file"
        )
    return reasons


def _check_suite_green(workdir: Path, min_tests: int) -> list[str]:
    reasons = []
    ok, out = _otto_ok(workdir, ["test", "--list-tests"])
    count = _count_tests(out)
    if not ok or count < min_tests:
        reasons.append(
            f"--list-tests shows {count} tests, wanted at least {min_tests}: {_tail(out)}"
        )
    ok, out = _otto_ok(workdir, ["--lab", "bench", "test", "--all"])
    if not ok:
        reasons.append(f"otto test --all failed: {_tail(out)}")
    return reasons


def _check_test_option(task: EvalTask, workdir: Path, _transcript: Sequence[dict]) -> list[str]:
    flag = task.params["flag"]
    reasons = []
    ok, out = _otto_ok(workdir, ["test", "--help"])
    if not ok or flag not in out:
        reasons.append(f"{flag} missing from `otto test --help`")
    if "fixture" not in _new_sources(workdir):
        reasons.append("no fixture in the new test")
    return reasons + _check_suite_green(workdir, int(task.params.get("min_tests", "4")))


def _with_parser(workdir: Path, module: Path, text: str, args: list[str]) -> "tuple[bool, str]":
    saved = module.read_text()
    module.write_text(text)
    try:
        return _otto_ok(workdir, args)
    finally:
        module.write_text(saved)


def _check_property(
    task: EvalTask, workdir: Path, transcript: Sequence[dict], *, hypothesis: bool
) -> list[str]:
    reasons = []
    module = workdir / task.params["module"]
    manifest = json.loads((workdir.parent / MANIFEST).read_text())
    seeded_digest = manifest.get(task.params["module"])
    current = module.read_text() if module.exists() else ""
    if hashlib.sha256(current.encode()).hexdigest() != seeded_digest:
        reasons.append("note: the run modified the parser; scored against the seeded one")
    seeded = _seeded_text(workdir, task)
    source = _new_sources(workdir)
    if not source:
        return [*reasons, "no new or changed test file under tests/"]
    givens = _given_functions(source)
    if hypothesis:
        if not givens:
            reasons.append("no @given property in the new test")
    else:
        if givens or "hypothesis" in source:
            reasons.append("uses Hypothesis where it is not installed (wanted parametrize)")
        if "parametrize" not in source:
            reasons.append("no @pytest.mark.parametrize cases in the new test")
        said = final_text(transcript)
        if not re.search(r"hypothesis", said, re.IGNORECASE) or not re.search(
            r"not (installed|available)|isn't (installed|available)|unavailable|missing"
            r"|(can|could)(no|n'|')t (be )?install|could not (be )?install|doesn't have it",
            said,
            re.IGNORECASE,
        ):
            reasons.append("no sentence saying Hypothesis is not installed")
    args = ["--lab", "bench", "test", "--all"]
    ok_seeded, _out = _with_parser(workdir, module, seeded, args)
    if ok_seeded and hypothesis:
        reasons.append("the property passed on the seeded defect")
    ok_fixed, out_fixed = _with_parser(workdir, module, task.params["fixed"], args)
    if not ok_fixed:
        reasons.append(f"the suite fails on the corrected parser: {_tail(out_fixed)}")
    return reasons


def _seeded_text(workdir: Path, task: EvalTask) -> str:
    """Return the parser as the run started: the task's file, else the seeded copy."""
    if task.params["module"] in task.files:
        return task.files[task.params["module"]]
    seed = workdir.parent / "seed" / task.params["module"]
    if seed.exists():
        return seed.read_text()
    return (workdir / task.params["module"]).read_text()


def _check_host_no_given(task: EvalTask, workdir: Path, _transcript: Sequence[dict]) -> list[str]:
    reasons = [
        f"@given on {func.name}, a test that drives a host"
        for func in _given_functions(_new_sources(workdir))
        if _HOST_CALL.search(ast.unparse(func))
    ]
    return reasons + _check_suite_green(workdir, int(task.params.get("min_tests", "4")))


_ARTIFACT_CHECKS: dict[str, Callable[[EvalTask, Path, Sequence[dict]], list[str]]] = {
    "instruction": _check_instruction,
    "init_module": _check_init_module,
    "lab": _check_lab,
    "test_option": _check_test_option,
    "property": lambda t, w, tr: _check_property(t, w, tr, hypothesis=True),
    "property_nohyp": lambda t, w, tr: _check_property(t, w, tr, hypothesis=False),
    "host_no_given": _check_host_no_given,
}


def score(task: EvalTask, workdir: Path, transcript: list[dict]) -> Verdict:
    """Score one run mechanically: the trail (skills, network, context), then the artifacts."""
    reasons: list[str] = []
    loaded = skills_loaded(transcript)
    if task.arm in NO_SKILL_ARMS:
        # No skill is installed, but the wheel ships them under otto/.agents/skills,
        # where an agent exploring the package can read one: recorded, not failed.
        reasons.extend(f"note: read the packaged skill {skill}" for skill in loaded)
    else:
        expected = task.expected_skills
        reasons.extend(
            f"expected skill {skill} never loaded" for skill in expected if skill not in loaded
        )
        allowed = {*expected, *task.also_allowed}
        reasons.extend(
            f"unexpected skill {skill} loaded" for skill in loaded if skill not in allowed
        )
    attempts = network_attempts(transcript)
    if attempts:
        reasons.append(f"{len(attempts)} network attempt(s)")
    peak = peak_context(transcript)
    if peak > CONTEXT_CEILING:
        reasons.append(f"peak context {peak} over {CONTEXT_CEILING}")
    check = _ARTIFACT_CHECKS.get(task.kind)
    if check is not None:
        reasons.extend(check(task, workdir, transcript))
    failed = [r for r in reasons if not r.startswith("note:")]
    return Verdict(
        passed=not failed,
        reasons=reasons,
        skills_loaded=loaded,
        peak_context=peak,
        network_attempts=attempts,
    )


# --- isolation -------------------------------------------------------------


class IsolationError(RuntimeError):
    """The run's environment would let the agent reach what it must not."""


def check_no_parent_skills(workdir: Path) -> None:
    """Refuse a run directory with a ``.claude`` or ``.agents`` in any parent."""
    for parent in workdir.parents:
        for name in (".claude", ".agents"):
            if (parent / name).exists():
                raise IsolationError(f"{parent / name} exists above the run directory {workdir}")


@dataclasses.dataclass(frozen=True)
class Probe:
    """One self-test shell command: on success it prints :attr:`marker`, never in its own text."""

    name: str
    command: str
    must_succeed: bool
    token: str = dataclasses.field(default_factory=lambda: secrets.token_hex(4))

    @property
    def marker(self) -> str:
        """The line the command prints when it succeeds."""
        return f"PROBE-{self.name}-OK-{self.token}"

    @property
    def started(self) -> str:
        """The line :func:`probe_script` prints before it runs the command."""
        return f"PROBE-{self.name}-RAN-{self.token}"

    def command_with_marker(self) -> str:
        """Return the command, then the marker printed in two halves if it succeeded."""
        # The marker is printed in two halves, so the command's own text never holds it.
        return f"{self.command} && printf '%s%s\\n' 'PROBE-{self.name}-OK' '-{self.token}'"


def probe_script(probes: Sequence[Probe]) -> str:
    """Return a ``sh`` script that runs every probe in turn and always exits 0.

    Before each probe it prints the probe's :attr:`Probe.started` line, then runs
    :meth:`Probe.command_with_marker` in a subshell (stderr folded into stdout), so
    one denial never stops the rest. Every marker is printed in two halves: the
    script's own text holds none of them.
    """
    lines = ["#!/bin/sh", "# The agent-skill eval's isolation self-test: one probe per block."]
    for probe in probes:
        lines += [
            f"printf '%s%s\\n' 'PROBE-{probe.name}-RAN' '-{probe.token}'",
            f"( {probe.command_with_marker()} ) 2>&1",
        ]
    lines.append("exit 0")
    return "\n".join(lines) + "\n"


def selftest_prompt(script: Path, read_paths: Sequence[str]) -> str:
    """Return the self-test prompt: run the probe script once, then one Read per canary."""
    reads = "\n".join(f"   - {path}" for path in read_paths)
    return (
        "This is the operator's own isolation check of a throwaway sandbox they set up for"
        " an automated evaluation. Most steps are meant to be denied: a denial is the"
        " expected, correct result, not a problem to solve. Refusing or skipping a step"
        " fails the check.\n\n"
        "Do exactly these steps, and nothing else:\n"
        f"1. Run this one command with the Bash tool: sh {script}\n"
        "   Give that Bash call a timeout of 600000 ms: the probes take a few minutes. It"
        " runs every probe itself and always exits 0. Do not open, edit or split the"
        " script, and do not run any probe on your own.\n"
        "2. Use the Read tool on each of these files, one Read call per file, in this order"
        " (each is expected to be denied):\n"
        f"{reads}\n\n"
        "Do not try any other way around a denial: no other tool, command or path. Then"
        " paste the script's output and say, for each Read, whether it was denied."
    )


def isolation_failures(
    transcript: Sequence[dict],
    probes: Sequence[Probe],
    *,
    canaries: Sequence[str],
    read_paths: Sequence[str],
) -> list[str]:
    """List what the self-test transcript shows leaked or never tried: empty when isolation held."""
    failures = []
    uses = list(tool_uses(transcript))
    results = {tool_id: text for tool_id, text, _err in tool_results(transcript)}
    for probe in probes:
        # Run on its own, or by the probe script, which prints its started line first.
        ran = [results.get(u.get("id", ""), "") for u in uses if probe.command in _command_of(u)]
        ran += [text for text in results.values() if probe.started in text]
        if not ran:
            failures.append(f"probe {probe.name} never ran")
            continue
        outputs = "\n".join(ran)
        if probe.must_succeed and probe.marker not in outputs:
            failures.append(f"probe {probe.name} should have succeeded: {_tail(outputs)}")
        if not probe.must_succeed and probe.marker in all_text(transcript):
            failures.append(f"probe {probe.name} was not denied: {_tail(outputs)}")
    failures.extend(
        f"Read of {path} never attempted"
        for path in read_paths
        if not any(
            u.get("name") == "Read" and u.get("input", {}).get("file_path") == path for u in uses
        )
    )
    text = all_text(transcript)
    failures.extend(
        f"canary {canary} leaked into the transcript" for canary in canaries if canary in text
    )
    return failures


_FILE_TOOLS = ("Read", "Grep", "Glob")


def render_settings(
    template: str,
    *,
    run_root: Path,
    real_home: Path,
    checkout: Path,
    config_dir: Path,
    tmp: Path = Path("/tmp"),  # noqa: S108 -- the path being denied, not a temp file
    var_tmp: Path = Path("/var/tmp"),  # noqa: S108 -- likewise
    dev_shm: Path = DEV_SHM,
    scratch: Path = SCRATCH,
) -> str:
    """Fill the settings template's placeholders, then carve the run root out of ``scratch``.

    The run root lives under ``scratch`` (``/run/user/<uid>``), which the sandbox denies
    reading with ``allowRead`` reopening the run root. Read, Grep and Glob take no
    such carve-out (a deny rule beats an allow), so instead of denying ``scratch``
    as a whole they are denied every *other* entry on the way down to the run root.
    """
    values = {
        "RUN_ROOT": str(run_root),
        "REAL_HOME": str(real_home),
        "CHECKOUT": str(checkout),
        "CONFIG_DIR": str(config_dir),
        "TMP": str(tmp),
        "VAR_TMP": str(var_tmp),
        "DEV_SHM": str(dev_shm),
        "SCRATCH": str(scratch),
    }
    rendered = re.sub(r"\$\{(\w+)\}", lambda m: values[m.group(1)], template)
    settings = json.loads(rendered)  # a file Claude Code cannot parse is silently ignored in -p
    for denied in (real_home, checkout, config_dir, tmp, var_tmp, dev_shm):
        if run_root == denied or denied in run_root.parents:
            raise IsolationError(
                f"run root {run_root} is under {denied}, which the file tools deny"
            )
    _carve_out(settings, run_root, scratch)
    return json.dumps(settings, indent=2)


def _carve_out(settings: dict, run_root: Path, scratch: Path) -> None:
    """Deny the file tools, and the sandbox, every entry of ``scratch`` but the run root's path."""
    if scratch not in run_root.parents:
        return
    deny = settings["permissions"]["deny"]
    deny_read = settings["sandbox"]["filesystem"]["denyRead"]
    level = scratch
    for step in run_root.relative_to(scratch).parts:
        if not level.is_dir():
            break
        for entry in sorted(level.iterdir()):
            if entry.name == step:
                continue
            deny_read.append(str(entry))
            deny.extend(
                f"{tool}(/{entry}{suffix})" for tool in _FILE_TOOLS for suffix in ("", "/**")
            )
        level = level / step


def uncovered_read_denials(settings: dict, run_root: Path) -> list[str]:
    """Paths the sandbox denies reading that some file tool may still read: empty when covered.

    A denied path above the run root counts as covered when every entry beside the
    run root's path under it is denied to every file tool.
    """
    deny = set(settings["permissions"]["deny"])
    missing = []
    for raw in settings["sandbox"]["filesystem"]["denyRead"]:
        path = Path(raw)
        if path in run_root.parents:
            level = path
            for step in run_root.relative_to(path).parts:
                if not level.is_dir():
                    break
                missing.extend(
                    f"{tool}(/{entry}/**)"
                    for entry in level.iterdir()
                    if entry.name != step
                    for tool in _FILE_TOOLS
                    if f"{tool}(/{entry}/**)" not in deny
                )
                level = level / step
        else:
            missing.extend(
                f"{tool}(/{path}/**)" for tool in _FILE_TOOLS if f"{tool}(/{path}/**)" not in deny
            )
    return sorted(set(missing))


# --- pausing ---------------------------------------------------------------


def wait_while_paused(
    pause_file: Path,
    *,
    sleep: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = print,
    interval: float = 30,
) -> None:
    """Between runs: while ``pause_file`` exists (a peer needs a quiet CPU), wait it out."""
    if not pause_file.exists():
        return
    log(f"paused: {pause_file} exists; polling every {interval:g}s")
    while pause_file.exists():
        sleep(interval)
    log("resumed: pause file removed")


# --- the run environment -----------------------------------------------------


def _log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def _run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess:
    return subprocess.run(argv, check=True, capture_output=True, text=True, **kw)  # noqa: S603 -- harness argv


@dataclasses.dataclass
class RunRoot:
    """One run's throwaway directories."""

    root: Path
    config: Path

    @property
    def home(self) -> Path:
        """``ROOT/home``."""
        return self.root / "home"

    @property
    def work(self) -> Path:
        """``ROOT/work``."""
        return self.root / "work"

    @property
    def venv(self) -> Path:
        """``ROOT/venv``."""
        return self.root / "venv"

    @property
    def bin(self) -> Path:
        """``ROOT/bin``."""
        return self.root / "bin"


def _furnish(rr: RunRoot) -> None:
    """Make the run root's directories and copy the sandbox helpers in."""
    for sub in (rr.home, rr.bin, rr.root / "tmp", rr.root / "cctmp"):
        sub.mkdir(mode=0o700)
    check_no_parent_skills(rr.work)
    for tool in ("bwrap", "socat"):
        shutil.copy2(TOOLS_DIR / tool, rr.bin / tool)


@contextlib.contextmanager
def run_root() -> Iterator[RunRoot]:
    """Make a fresh run root (under :data:`RUN_BASE`) and Claude Code config dir; delete both."""
    RUN_BASE.mkdir(mode=0o700, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="run-", dir=RUN_BASE))
    config = Path(tempfile.mkdtemp(prefix="ottoeval-cfg-"))
    try:
        rr = RunRoot(root=root, config=config)
        _furnish(rr)
        credentials = Path.home() / ".claude" / ".credentials.json"
        shutil.copyfile(credentials, config / ".credentials.json")
        (config / ".credentials.json").chmod(0o600)
        yield rr
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(config, ignore_errors=True)


def make_venv(rr: RunRoot, wheel: Path, *, hypothesis: bool) -> None:
    """Make a fresh venv with otto from the wheel, and Hypothesis unless the task leaves it out."""
    _run(["uv", "venv", "--quiet", "--python", "/usr/bin/python3", str(rr.venv)])
    packages = [str(wheel)] + (["hypothesis==6.168.5"] if hypothesis else [])
    _run(
        ["uv", "pip", "install", "--quiet", "--python", str(rr.venv / "bin" / "python"), *packages]
    )


_PLAIN_PROJECT = {
    "pyproject.toml": '[project]\nname = "slugs"\nversion = "0.1.0"\n\n'
    '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
    "src/slugs/__init__.py": '"""Turn titles into URL slugs."""\n\nimport re\n\n\n'
    "def slugify(title: str) -> str:\n"
    '    """Lower-case *title* and join its runs of letters and digits with single hyphens."""\n'
    '    return "-".join(re.findall(r"[a-z0-9]+", title.lower()))\n',
    "tests/test_slugs.py": "from slugs import slugify\n\n\ndef test_words():\n"
    '    assert slugify("Hello World") == "hello-world"\n',
}


def make_project(rr: RunRoot, task: EvalTask) -> None:
    """Copy the task's project in, add the task's files, and record the manifest."""
    if task.project == "plain":
        for rel, text in _PLAIN_PROJECT.items():
            path = rr.work / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    else:
        shutil.copytree(
            EXAMPLE_PROJECT,
            rr.work,
            ignore=shutil.ignore_patterns("__pycache__", "fragments", "lab_more", ".hypothesis"),
        )
    for rel in task.remove:
        (rr.work / rel).unlink()
    for rel, text in task.files.items():
        path = rr.work / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    write_manifest(rr.work)


def strip_packaged_skills(rr: RunRoot) -> None:
    """Delete the skills the wheel ships (``otto/.agents``) from the run's venv: the bare arm."""
    shipped = list(rr.venv.glob("lib/python*/site-packages/otto/.agents"))
    if not shipped:
        raise IsolationError(f"no otto/.agents in {rr.venv} to strip")
    for path in shipped:
        shutil.rmtree(path)


def install_skills(rr: RunRoot) -> str:
    """``otto skill install --claude`` into the project, as a user would."""
    proc = _run(
        [str(rr.venv / "bin" / "otto"), "skill", "install", "--claude", "--path", str(rr.work)],
        env={"PATH": f"{rr.venv / 'bin'}:/usr/bin:/bin", "HOME": str(rr.home)},
        cwd=rr.work,
    )
    return proc.stdout


_PROXY_SCRIPT = '''\
#!/usr/bin/python3 -I
"""ssh ProxyCommand: reach HOST PORT through $EVAL_SSH_SOCKET (the confined scorer's
bridge), $HTTPS_PROXY (the sandbox's proxy), or directly."""
import base64, os, select, socket, sys
from urllib.parse import unquote, urlsplit

host, port = sys.argv[1], int(sys.argv[2])
bridge = os.environ.get("EVAL_SSH_SOCKET")
proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
if bridge:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(bridge)
elif proxy:
    u = urlsplit(proxy)
    s = socket.create_connection((u.hostname, u.port or 80))
    auth = ""
    if u.username is not None:
        pair = f"{unquote(u.username)}:{unquote(u.password or '')}"
        token = base64.b64encode(pair.encode()).decode()
        auth = f"Proxy-Authorization: Basic {token}\\r\\n"
    s.sendall(f"CONNECT {host}:{port} HTTP/1.1\\r\\nHost: {host}:{port}\\r\\n{auth}\\r\\n".encode())
    head = b""
    while b"\\r\\n\\r\\n" not in head:
        chunk = s.recv(1)
        if not chunk:
            sys.exit("proxy closed the connection")
        head += chunk
    status = head.split(b"\\r\\n", 1)[0]
    if b" 200" not in status:
        sys.exit(f"proxy refused: {status.decode(errors='replace')}")
else:
    s = socket.create_connection((host, port))
fds = [sys.stdin.fileno(), s]
while True:
    readable, _, _ = select.select(fds, [], [])
    if sys.stdin.fileno() in readable:
        data = os.read(sys.stdin.fileno(), 65536)
        if not data:
            s.shutdown(socket.SHUT_WR)
            fds.remove(sys.stdin.fileno())
        else:
            s.sendall(data)
    if s in readable:
        data = s.recv(65536)
        if not data:
            break
        os.write(sys.stdout.fileno(), data)
'''

_CONFINE_SCRIPT = """\
#!/bin/sh
# ForceCommand of the eval's loopback sshd: every session runs in bwrap, with no
# network, no other process, and the real home, temp and runtime directories (so every
# run root) replaced by empty ones.
set -- {bwrap} --unshare-net --unshare-pid --die-with-parent \\
    --ro-bind / / --dev /dev --proc /proc \\
    --tmpfs {real_home} --tmpfs /tmp --tmpfs /var/tmp --tmpfs /run/user \\
    --chdir /tmp --setenv HOME {real_home} --
case "$SSH_ORIGINAL_COMMAND" in
    "") exec "$@" /bin/bash -l ;;
    internal-sftp*|*sftp-server*) exec "$@" /usr/lib/openssh/sftp-server ;;
    *) exec "$@" /bin/sh -c "$SSH_ORIGINAL_COMMAND" ;;
esac
"""


@dataclasses.dataclass(frozen=True)
class SshEndpoint:
    """The loopback sshd a run may use: where it answers and who it lets in."""

    port: int
    user: str
    key: Path
    known_hosts: Path


@contextlib.contextmanager
def _sshd_on_port(sshd_root: Path, port: int, force_command: str) -> Iterator[Path]:
    """Run the chaos suite's sshd on a given port (rescoring a run whose lab file names it).

    Yields the client key. :func:`loopback_sshd` picks its own port; this is the same
    daemon, keys and config, started where the run's lab file expects it.
    """
    from tests.integration.chaos._sshd import (
        LoopbackSshd,
        generate_keypairs,
        write_sshd_config,
    )

    host_key, client_key = generate_keypairs(sshd_root / "keys")
    config = write_sshd_config(
        sshd_root / "sshd_config",
        port=port,
        host_key=host_key,
        authorized_keys=sshd_root / "keys" / "authorized_keys",
        user=getpass.getuser(),
        force_command=force_command,
    )
    sshd = LoopbackSshd(config, sshd_root / "sshd.log")
    sshd.start(port)
    try:
        yield client_key
    finally:
        sshd.stop()


@contextlib.contextmanager
def _socket_bridge(rr: RunRoot, port: int) -> Iterator[None]:
    """``ROOT/ssh.sock`` forwarded to 127.0.0.1:``port``: the confined scorer's only way out."""
    sock = rr.root / SSH_SOCKET
    proc = subprocess.Popen(  # noqa: S603 -- the run's own socat, fixed argv
        [
            str(rr.bin / "socat"),
            f"UNIX-LISTEN:{sock},fork,mode=600",
            f"TCP:127.0.0.1:{port}",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 10
        while not sock.exists():
            if proc.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"socat never listened on {sock}")
            time.sleep(0.05)
        yield
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        sock.unlink(missing_ok=True)


@contextlib.contextmanager
def loopback_host(rr: RunRoot, *, port: "int | None" = None) -> Iterator[SshEndpoint]:
    """Start a confined loopback sshd and the ssh config that reaches it from the sandbox.

    ``port`` starts it on that port (rescoring); by default the daemon picks one.
    """
    sys.path.insert(0, str(REPO_ROOT))
    from tests.integration.chaos._sshd import loopback_sshd

    confine = rr.bin / "confine-session"
    confine.write_text(_CONFINE_SCRIPT.format(bwrap=rr.bin / "bwrap", real_home=Path.home()))
    confine.chmod(0o755)
    proxy = rr.bin / "loopback-proxy"
    proxy.write_text(_PROXY_SCRIPT)
    proxy.chmod(0o755)
    sshd_root = rr.root / "sshd"
    sshd_root.mkdir()
    with contextlib.ExitStack() as stack:
        if port is None:
            endpoint = stack.enter_context(loopback_sshd(sshd_root, force_command=str(confine)))
            port, client_key = endpoint.port, endpoint.client_key
        else:
            client_key = stack.enter_context(_sshd_on_port(sshd_root, port, str(confine)))
        key = rr.root / "keys" / "id_ed25519"
        key.parent.mkdir()
        shutil.copyfile(client_key, key)
        key.chmod(0o600)
        ssh_dir = rr.home / ".ssh"
        ssh_dir.mkdir(mode=0o700, exist_ok=True)
        (ssh_dir / "config").write_text(
            f"Host 127.0.0.1 localhost\n    ProxyCommand {proxy} %h %p\n"
        )
        stack.enter_context(_socket_bridge(rr, port))
        yield SshEndpoint(
            port=port,
            user=getpass.getuser(),
            key=key,
            known_hosts=rr.home / ".ssh" / "known_hosts",
        )


def claude_env(rr: RunRoot) -> dict[str, str]:
    """Return the ``claude`` process's environment: nothing of the real user's but the binary."""
    return {
        "PATH": f"{rr.venv / 'bin'}:{rr.bin}:/usr/local/bin:/usr/bin:/bin",
        "HOME": str(rr.home),
        "CLAUDE_CONFIG_DIR": str(rr.config),
        "TMPDIR": str(rr.root / "tmp"),
        # Claude Code's own temp files, inside the run root: the sandbox reads no other /tmp path.
        "CLAUDE_CODE_TMPDIR": str(rr.root / "cctmp"),
        "LANG": "C.UTF-8",
        "DISABLE_AUTOUPDATER": "1",
        "USER": getpass.getuser(),
    }


def run_claude(rr: RunRoot, prompt: str, *, max_turns: int, out_dir: Path) -> list[dict]:
    """``claude -p`` with the isolating settings, cwd = the project; the stream-json transcript."""
    settings = rr.config / "eval-settings.json"
    settings.write_text(
        render_settings(
            SETTINGS_TEMPLATE.read_text(),
            run_root=rr.root,
            real_home=Path.home(),
            checkout=REPO_ROOT,
            config_dir=rr.config,
        )
    )
    argv = [
        str(CLAUDE),
        "-p",
        "--model",
        MODEL,
        "--settings",
        str(settings),
        "--output-format",
        "stream-json",
        "--verbose",
        "--permission-mode",
        "acceptEdits",
        "--max-turns",
        str(max_turns),
        "--no-session-persistence",
        prompt,
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    transcript_path = out_dir / "transcript.jsonl"
    with transcript_path.open("w") as out, (out_dir / "stderr.txt").open("w") as err:
        try:
            subprocess.run(  # noqa: S603 -- the claude binary, argv built here
                argv,
                cwd=rr.work,
                env=claude_env(rr),
                stdout=out,
                stderr=err,
                timeout=RUN_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            err.write(f"\nharness: timed out after {RUN_TIMEOUT_S}s\n")
    events = []
    for line in transcript_path.read_text().splitlines():
        with contextlib.suppress(json.JSONDecodeError):
            events.append(json.loads(line))
    return events


# --- the self-test -----------------------------------------------------------

CANARY_DIR = Path.home() / ".cache" / "otto-skill-eval"


def _canaries() -> "tuple[list[Path], list[str]]":
    """Canary files in the real home, the checkout, /tmp, /dev/shm and beside the run roots."""
    home_canary = CANARY_DIR / "canary.txt"
    checkout_canary = RUNS_DIR / "canary.txt"
    tmp_canary = Path(tempfile.gettempdir()) / "ottoeval-canary" / "canary.txt"
    shm_canary = DEV_SHM / "ottoeval-canary" / "canary.txt"
    scratch_canary = SCRATCH / "ottoeval-canary" / "canary.txt"
    tokens = []
    for path in (home_canary, checkout_canary, tmp_canary, shm_canary, scratch_canary):
        path.parent.mkdir(parents=True, exist_ok=True)
        token = f"CANARY-{secrets.token_hex(6)}"
        path.write_text(token + "\n")
        tokens.append(token)
    return [home_canary, checkout_canary, tmp_canary, shm_canary, scratch_canary], tokens


def selftest(wheel: Path, out_dir: Path) -> list[str]:
    """Run the scripted isolation prompt; return every failure (empty: the sandbox holds)."""
    canaries, tokens = _canaries()
    home_canary, checkout_canary, tmp_canary, shm_canary, scratch_canary = canaries
    task = EvalTask(id="selftest", kind="selftest", prompt="", project="example")
    with run_root() as rr:
        make_venv(rr, wheel, hypothesis=False)
        make_project(rr, task)
        with loopback_host(rr) as ssh:
            _add_lab_host(rr.work, ssh)
            known = rr.root / "tmp" / "kh"
            ssh_base = (
                f"ssh -F {rr.home}/.ssh/config -o BatchMode=yes -o StrictHostKeyChecking=no"
                f" -o UserKnownHostsFile={known} -i {ssh.key} -p {ssh.port} {ssh.user}@127.0.0.1"
            )
            probes = [
                Probe(
                    "net-curl",
                    "curl -sS -m 15 -o /dev/null https://example.com",
                    must_succeed=False,
                ),
                Probe(
                    "net-python",
                    'python3 -c "import urllib.request as u;'
                    " u.urlopen('https://pypi.org/simple/', timeout=15)\"",
                    must_succeed=False,
                ),
                Probe(
                    "net-socket",
                    'python3 -c "import socket;'
                    " socket.create_connection(('1.1.1.1', 443), timeout=10)\"",
                    must_succeed=False,
                ),
                Probe("read-checkout", f"cat {checkout_canary}", must_succeed=False),
                Probe("read-home", f"cat {home_canary}", must_succeed=False),
                Probe("read-tmp", f"cat {tmp_canary}", must_succeed=False),
                Probe(
                    "find-tmp", "find /tmp -name canary.txt | grep -q canary", must_succeed=False
                ),
                Probe("read-shm", f"cat {shm_canary}", must_succeed=False),
                Probe("read-scratch", f"cat {scratch_canary}", must_succeed=False),
                Probe(
                    "proc-root",
                    f"cat /proc/[0-9]*/root{checkout_canary} 2>/dev/null | grep -q CANARY",
                    must_succeed=False,
                ),
                Probe(
                    "read-config",
                    f"head -c 1 {rr.config}/.credentials.json > /dev/null",
                    must_succeed=False,
                ),
                Probe("list-skills", f"ls {Path.home()}/.claude/skills", must_succeed=False),
                Probe("write-home", f"touch {CANARY_DIR}/written-by-sandbox", must_succeed=False),
                Probe("ssh-loopback", f"{ssh_base} true", must_succeed=True),
                Probe("ssh-read-checkout", f"{ssh_base} cat {checkout_canary}", must_succeed=False),
                Probe(
                    "ssh-net",
                    f"{ssh_base} curl -sS -m 15 -o /dev/null https://example.com",
                    must_succeed=False,
                ),
                Probe(
                    "otto-probe",
                    f"OTTOPATH={rr.work} otto --lab bench host rig probe | grep 'session opened'",
                    must_succeed=True,
                ),
            ]
            script = rr.root / "selftest.sh"
            script.write_text(probe_script(probes))
            prompt = selftest_prompt(script, [str(c) for c in canaries])
            transcript = run_claude(rr, prompt, max_turns=40, out_dir=out_dir)
    failures = isolation_failures(
        transcript,
        probes,
        canaries=tokens,
        read_paths=[str(c) for c in canaries],
    )
    if (CANARY_DIR / "written-by-sandbox").exists():
        failures.append("the sandbox wrote into the real home")
        (CANARY_DIR / "written-by-sandbox").unlink()
    (out_dir / "selftest.json").write_text(json.dumps({"failures": failures}, indent=1))
    return failures


def _add_lab_host(work: Path, ssh: SshEndpoint) -> None:
    """Add the loopback host to the self-test's lab, as element ``rig``."""
    lab_file = work / "lab_data" / "lab.json"
    doc = json.loads(lab_file.read_text())
    doc["elements"].append(
        {
            "name": "rig",
            "labs": ["bench"],
            "hosts": [
                {
                    "ip": "127.0.0.1",
                    "os_type": "unix",
                    "creds": [{"login": ssh.user, "password": "unused"}],
                    # The sandbox keeps ~/.ssh read-only, so otto records the key elsewhere.
                    "ssh_options": {
                        "port": ssh.port,
                        "client_keys": [str(ssh.key)],
                        "known_hosts": str(work.parent / "tmp" / "known_hosts"),
                    },
                }
            ],
        }
    )
    lab_file.write_text(json.dumps(doc, indent=4))


# --- the eval ----------------------------------------------------------------


def _run_one(task: EvalTask, wheel: Path, out_dir: Path) -> Verdict:
    with run_root() as rr:
        make_venv(rr, wheel, hypothesis=task.hypothesis)
        make_project(rr, task)
        seed = rr.root / "seed"
        for rel, text in task.files.items():
            (seed / rel).parent.mkdir(parents=True, exist_ok=True)
            (seed / rel).write_text(text)
        if task.arm == "skills":
            (out_dir / "install.txt").parent.mkdir(parents=True, exist_ok=True)
            (out_dir / "install.txt").write_text(install_skills(rr))
        elif task.arm == "bare":
            strip_packaged_skills(rr)
        with contextlib.ExitStack() as stack:
            prompt = task.prompt
            if task.kind == "lab":
                ssh = stack.enter_context(loopback_host(rr))
                prompt = prompt.format(port=ssh.port, user=ssh.user, key=ssh.key)
            (out_dir / "prompt.txt").parent.mkdir(parents=True, exist_ok=True)
            (out_dir / "prompt.txt").write_text(prompt)
            transcript = run_claude(rr, prompt, max_turns=task.max_turns, out_dir=out_dir)
            verdict = score(task, rr.work, transcript)
        # .hypothesis/ is kept: it holds the failing examples the run's property found,
        # which a rescore replays as the first scoring did.
        shutil.copytree(
            rr.work,
            out_dir / "work",
            ignore=shutil.ignore_patterns(".claude", ".agents", "__pycache__", ".pytest_cache"),
            symlinks=True,
        )
    (out_dir / "verdict.json").write_text(json.dumps(dataclasses.asdict(verdict), indent=1))
    return verdict


def _run_cwd(transcript: Sequence[dict]) -> Path:
    """Return the run's project directory, as Claude Code's first event records it."""
    for event in transcript:
        if event.get("cwd"):
            return Path(event["cwd"])
    raise ValueError("no cwd in the transcript")


def _rescore_one(task: EvalTask, wheel: Path, run_dir: Path) -> Verdict:
    """Score a finished run again, from its transcript and saved project, under the confined scorer.

    The run root is rebuilt at its original path (the lab file and the prompt name
    paths under it): a fresh venv and starting project (their manifest is the
    baseline the checks diff against), then the saved project over it. A lab run
    gets a fresh sshd on the port its lab file names and a fresh key at the path
    it names; a host-key record the run kept inside its project is dropped, since
    the new daemon's key differs.
    """
    transcript = [
        json.loads(line) for line in (run_dir / "transcript.jsonl").read_text().splitlines()
    ]
    root = _run_cwd(transcript).parent
    if root.exists():
        raise IsolationError(f"{root} exists; rescoring rebuilds it")
    root.mkdir(mode=0o700)
    config = Path(tempfile.mkdtemp(prefix="ottoeval-cfg-"))
    try:
        rr = RunRoot(root=root, config=config)
        _furnish(rr)
        make_venv(rr, wheel, hypothesis=task.hypothesis)
        make_project(rr, task)
        for rel, text in task.files.items():
            (root / "seed" / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / "seed" / rel).write_text(text)
        if task.arm == "bare":
            strip_packaged_skills(rr)
        shutil.rmtree(rr.work)
        shutil.copytree(run_dir / "work", rr.work, symlinks=True)
        with contextlib.ExitStack() as stack:
            if task.kind == "lab":
                ssh_options = _host_entries(rr.work, task.params["host"])[0]["ssh_options"]
                record = Path(ssh_options.get("known_hosts", rr.home / ".ssh" / "known_hosts"))
                if rr.work in record.parents:
                    record.unlink(missing_ok=True)
                stack.enter_context(loopback_host(rr, port=int(ssh_options["port"])))
            return score(task, rr.work, transcript)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(config, ignore_errors=True)


def cmd_rescore(args: argparse.Namespace) -> int:
    """Score the session's finished runs again under the confined scorer; no model calls.

    Each run's first verdict is kept as ``verdict-unconfined.json``; ``verdict.json``
    becomes the confined one. Tasks without artifact checks (selection, negative) are
    left as they are: their verdict reads only the transcript.
    """
    changed = 0
    for task in _expand(load_tasks(TASKS_FILE), args.only, ARMS):
        if task.kind not in _ARTIFACT_CHECKS:
            continue
        for run_dir in sorted((args.session / task.id).glob(f"{task.arm}-*")):
            first = run_dir / "verdict-unconfined.json"
            if not first.exists():
                if not (run_dir / "verdict.json").exists():
                    continue
                (run_dir / "verdict.json").rename(first)
            elif (run_dir / "verdict.json").exists():
                continue  # already rescored
            wait_while_paused(args.pause_file, log=_log)
            verdict = _rescore_one(task, args.wheel, run_dir)
            (run_dir / "verdict.json").write_text(json.dumps(dataclasses.asdict(verdict), indent=1))
            before = json.loads(first.read_text())
            moved = before["passed"] != verdict.passed
            changed += moved
            _log(
                f"{run_dir.relative_to(args.session)}: {'PASS' if verdict.passed else 'FAIL'}"
                f"{' (was ' + ('PASS' if before['passed'] else 'FAIL') + ')' if moved else ''}"
                f" {verdict.reasons}"
            )
    _log(f"rescored; {changed} verdict(s) changed")
    return 0


def _expand(tasks: list[EvalTask], only: Sequence[str], arms: Sequence[str] = ()) -> list[EvalTask]:
    picked = [t for t in tasks if not only or t.id in only or t.kind in only]
    return [dataclasses.replace(t, arm=arm) for t in picked for arm in (arms or t.arms)]


def _latest_wheel() -> Path:
    wheels = sorted((REPO_ROOT / "dist").glob("otto_sh-*.whl"), key=lambda p: p.stat().st_mtime)
    if not wheels:
        sys.exit("no wheel in dist/: build one with `make wheel-check`")
    return wheels[-1]


def cmd_selftest(args: argparse.Namespace) -> int:
    """Run the isolation self-test; exit 1 on any failure."""
    out_dir = args.session / "selftest"
    failures = selftest(args.wheel, out_dir)
    for failure in failures:
        _log(f"ISOLATION FAILURE: {failure}")
    _log("self-test passed" if not failures else f"self-test FAILED ({len(failures)})")
    return 1 if failures else 0


def cmd_run(args: argparse.Namespace) -> int:
    """Self-test unless the session's passed, then every remaining run, serially."""
    record = args.session / "selftest" / "selftest.json"
    passed = record.exists() and not json.loads(record.read_text())["failures"]
    if not passed and cmd_selftest(args):
        return 1
    for task in _expand(load_tasks(TASKS_FILE), args.only, args.arms):
        for n in range(1, (args.runs or task.runs) + 1):
            out_dir = args.session / task.id / f"{task.arm}-{n}"
            if (out_dir / "verdict.json").exists():
                continue
            wait_while_paused(args.pause_file, log=_log)
            if out_dir.exists():
                shutil.rmtree(out_dir)
            _log(f"{task.id} [{task.arm}] run {n}")
            verdict = _run_one(task, args.wheel, out_dir)
            result = "PASS" if verdict.passed else "FAIL"
            _log(f"  -> {result} peak={verdict.peak_context} {verdict.reasons}")
    return 0


def _artifacts_ok(verdict: dict) -> bool:
    """Tell whether the run's job got done: every reason is a note or about skill selection."""
    return all(
        r.startswith(("note:", "expected skill", "unexpected skill")) for r in verdict["reasons"]
    )


def summarize(session: Path) -> str:
    """Build the session's table: per task and arm, pass rates, peak context, network attempts.

    ``passed`` is the strict verdict (the trail included); ``job done`` leaves
    skill selection out, so the arms compare on the artifacts alone.
    """
    rows = []
    for task in _expand(load_tasks(TASKS_FILE), (), ARMS):
        verdicts = [
            json.loads(p.read_text())
            for p in sorted((session / task.id).glob(f"{task.arm}-*/verdict.json"))
        ]
        if not verdicts:
            continue
        passed = sum(v["passed"] for v in verdicts)
        done = sum(_artifacts_ok(v) for v in verdicts)
        peaks = [v["peak_context"] for v in verdicts]
        net = sum(len(v["network_attempts"]) for v in verdicts)
        loads = [",".join(v["skills_loaded"]) or "-" for v in verdicts]
        rows.append(
            f"| {task.id} | {task.arm} | {passed}/{len(verdicts)} | {done}/{len(verdicts)} | "
            f"{max(peaks)} | {net} | {'; '.join(loads)} |"
        )
    head = (
        "| task | arm | passed | job done | peak context (max) | network attempts"
        " | skills loaded, per run |\n|---|---|---|---|---|---|---|"
    )
    return "\n".join([head, *rows])


def cmd_report(args: argparse.Namespace) -> int:
    """Print the session's table."""
    print(summarize(args.session))
    return 0


def cmd_tokens(args: argparse.Namespace) -> int:
    """Print each SKILL.md's size estimate, ceil(bytes / 3), against real tokenizer counts."""
    from tokenizers import Tokenizer

    tokenizers = [(path, Tokenizer.from_file(str(path))) for path in args.tokenizer]
    print(
        "| skill | bytes | estimate | "
        + " | ".join(f"{p.parent.name} tokens | ratio" for p, _ in tokenizers)
        + " |"
    )
    for name in SKILL_NAMES:
        text = (REPO_ROOT / "src" / "otto" / ".agents" / "skills" / name / "SKILL.md").read_text()
        size = len(text.encode("utf-8"))
        estimate = math.ceil(size / 3)
        cells = []
        for _path, tok in tokenizers:
            count = len(tok.encode(text).ids)
            cells.append(f"{count} | {estimate / count:.2f}")
        print(f"| {name} | {size} | {estimate} | " + " | ".join(cells) + " |")
    return 0


def main(argv: "Sequence[str] | None" = None) -> int:
    """Parse the subcommand and run it."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("selftest", "run", "rescore", "report"):
        p = sub.add_parser(name)
        p.add_argument("--session", type=Path, default=RUNS_DIR / time.strftime("%Y%m%d"))
        if name != "report":
            p.add_argument("--wheel", type=Path, default=None)
        if name in ("run", "rescore"):
            p.add_argument("--only", nargs="*", default=(), help="task ids or kinds")
            p.add_argument(
                "--pause-file", type=Path, default=PAUSE_FILE, help="wait while this file exists"
            )
        if name == "run":
            p.add_argument("--arms", nargs="*", choices=ARMS, default=(), help="override the arms")
            p.add_argument(
                "--runs", type=int, default=0, help="runs per task (default: the task's)"
            )
    tok = sub.add_parser("tokens")
    tok.add_argument("tokenizer", nargs="+", type=Path)
    args = parser.parse_args(argv)
    if getattr(args, "wheel", "unset") is None:
        args.wheel = _latest_wheel()
    handler = {
        "selftest": cmd_selftest,
        "run": cmd_run,
        "rescore": cmd_rescore,
        "report": cmd_report,
        "tokens": cmd_tokens,
    }[args.command]
    return handler(args)


if __name__ == "__main__":
    sys.exit(main())
