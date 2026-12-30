"""The names and keys of the bed's ready-made parts: images and the Zephyr workspaces.

One package (:data:`PACKAGE`) holds every part, tagged ``<part>-<key>``. A part is an image target
of ``scripts/bed/image/Dockerfile`` (:data:`runner_bed.TARGETS`) or ``workspaces-<group>`` for
each group a lane of :data:`hosted.RUNNER_LANES` builds products for. The key is a hash over what
decides the content: for an image the Dockerfile, its ignore file and the files its stages
``COPY``; for workspaces the recipe and the versions, SDKs and patches of the group
(``zephyr_guests.workspace_lines``), the install root, the Python and :data:`LAYOUT`. A key that
cannot be computed is an :class:`InputsError`, never a key that leaves an input out.
"""

import enum
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from scripts.bed import hosted, zephyr_guests
from scripts.bed.base_images import FROM_LINE, machine_architecture
from scripts.bed.registry import Layer, Package, RegistryError
from scripts.bed.runner_bed import BED_DOCKERFILE, ROOT, TARGETS, TIMED_OUT, BedError, Shell

PACKAGE = "ludachrish3/otto-sh-bed"
"""The package, ``owner/name`` below ``ghcr.io``."""
LAYOUT = "1"
"""The layout of the workspaces archive: raised when what the archive holds, or where, changes."""
REVISIONS: "dict[str, int]" = {
    "host": 1,
    "busybox": 1,
    "modules": 1,
    "chaos": 1,
    "zephyr": 1,
    "workspaces-arm": 1,
}
"""One number for each part, in its key. Only ever raised, a revert of a raise too: a part that
was found bad is left behind by raising its number, and a lowered number would ask for the key of
the bad one again."""
KEY_NAME = "sh.otto.bed.key"
"""The label of an image and the annotation of the workspaces' manifest that name the whole tag:
what ``main`` signs, so that a signature of one part is of no use for another."""
REPOSITORY = "ludachrish3/otto-sh"
SIGNER = f"{REPOSITORY}/.github/workflows/bed-images.yml"
"""The workflow file whose run makes the signature, as ``gh attestation verify`` names it."""
SOURCE_REF = "refs/heads/main"
VERIFY_LIMIT_S = 60
"""How long one ``gh`` command may run, and how long the registry may take for the manifest, and
again for the config blob: a ``gh`` that takes its whole limit leaves the read its own."""
WORKSPACES = "workspaces-"
_IMAGE_HEADER = "bed-image-inputs 1"
_WORKSPACES_HEADER = "bed-workspaces-inputs 1"
_IGNORE_FILE = BED_DOCKERFILE + ".dockerignore"
_ROOT_IGNORE_FILE = ".dockerignore"
_BUILD_CONTEXTS = frozenset({"firmware"})
"""The named build contexts a ``RUN --mount`` may read: not in the checkout, and pinned elsewhere
(the SDK's host tools, by ``zephyr_guests.json``, which the ``chaos`` stage copies)."""
_INSTRUCTIONS = frozenset(
    {"ARG", "ENV", "CMD", "ENTRYPOINT", "LABEL", "STOPSIGNAL", "USER", "WORKDIR"}
    | {"EXPOSE", "SHELL", "VOLUME", "HEALTHCHECK"}
)
"""The instructions that read nothing of the checkout; the Dockerfile's text is in the key."""
_HEREDOC = re.compile(r"<<-?\s*[\"']?\w")
_WILDCARD = re.compile(r"[*?\[]")
_VERSION = re.compile(r"Python (\d+\.\d+)")
_KEY_LENGTH = 32


class InputsError(BedError):
    """A key that cannot be computed: the message names the input or the form."""


def _revision(part: str) -> int:
    try:
        return REVISIONS[part]
    except KeyError:
        raise InputsError(f"{part} has no number in REVISIONS") from None


def parts() -> "list[str]":
    """Return every part: the image targets, then ``workspaces-<group>`` for each product group."""
    groups = sorted({lane.products for lane in hosted.RUNNER_LANES.values() if lane.products})
    return [target.name for target in TARGETS] + [f"{WORKSPACES}{group}" for group in groups]


def recipe_environment() -> "dict[str, str]":
    """Return the environment the workspaces' recipe runs in, and the key asks Python in.

    ``uv run`` puts its own Python first on ``PATH``, and ``zephyr_build.sh`` calls ``python3``:
    without the virtual environment and its ``bin`` the key and the recipe have one interpreter.
    ``GH_TOKEN`` is not for a recipe.
    """
    environment = dict(os.environ)
    environment.pop("GH_TOKEN", None)
    venv = environment.pop("VIRTUAL_ENV", None)
    if venv:
        skip = os.path.normpath(Path(venv) / "bin")
        kept = [
            p for p in environment.get("PATH", "").split(os.pathsep) if os.path.normpath(p) != skip
        ]
        environment["PATH"] = os.pathsep.join(kept)
    return environment


# -- images ----------------------------------------------------------------------------------


@dataclass
class _Stage:
    base: str
    lines: "list[tuple[str, str]]" = field(default_factory=list)


def _stages(text: str) -> "dict[str, _Stage]":
    """Return the stages of the Dockerfile *text* by lower-case name, each with its instructions."""
    stages: "dict[str, _Stage]" = {}
    current: "_Stage | None" = None
    pending = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not pending and (not line or line.startswith("#")):
            continue
        if pending and line.startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        logical = (pending + line).strip()
        pending = ""
        keyword, _, rest = logical.partition(" ")
        keyword = keyword.upper()
        if keyword == "FROM":
            found = FROM_LINE.match(logical)
            if not found:
                raise InputsError(f"cannot read the stage in the Dockerfile line: {logical}")
            current = _Stage(found.group(1).lower())
            stages[(found.group(2) or str(len(stages))).lower()] = current
        elif current is None:
            if keyword != "ARG":
                raise InputsError(f"the Dockerfile has {keyword} before its first FROM")
        else:
            current.lines.append((keyword, rest.strip()))
    if pending:
        raise InputsError("the Dockerfile ends inside a line continued with a backslash")
    return stages


def _chain(stages: "dict[str, _Stage]", target: str) -> "list[_Stage]":
    """Return the stage *target* and each stage its ``FROM`` names, in this file."""
    name = target.lower()
    if name not in stages:
        raise InputsError(f"the Dockerfile has no stage {target}")
    chain: "list[_Stage]" = []
    while name in stages and stages[name] not in chain:
        chain.append(stages[name])
        name = stages[name].base
    return chain


def _check_run(rest: str) -> None:
    if _HEREDOC.search(rest):
        raise InputsError(f"the reader does not know a heredoc in: RUN {rest[:60]}")
    try:
        words = shlex.split(rest, posix=True)
    except ValueError as exc:
        raise InputsError(f"the reader cannot split RUN {rest[:60]}: {exc}") from exc
    for word in words:
        if not word.startswith("--"):
            break
        fields = dict(part.partition("=")[::2] for part in word.removeprefix("--mount=").split(","))
        if not (
            word.startswith("--mount=")
            and fields.get("type") == "bind"
            and fields.get("from") in _BUILD_CONTEXTS
        ):
            raise InputsError(f"the reader does not know the form RUN {word}")


def _copy_sources(rest: str) -> "list[str]":
    if _HEREDOC.search(rest) or rest.startswith("["):
        raise InputsError(f"the reader does not know the form COPY {rest[:60]}")
    words = rest.split()
    if any(word.startswith("--") for word in words):
        raise InputsError(f"the reader does not know a flag of COPY: {rest[:60]}")
    if len(words) < 2:  # noqa: PLR2004 -- a source and a destination
        raise InputsError(f"COPY {rest} names no source or no destination")
    sources = words[:-1]
    for source in sources:
        if "$" in source or _WILDCARD.search(source):
            raise InputsError(f"the reader does not know a variable or a wildcard in {source}")
    return sources


def _ignore_rules(text: str) -> "list[tuple[re.Pattern[str], bool]]":
    """Return the rules of a ``.dockerignore``: a pattern for a path, and a re-include flag."""
    rules: "list[tuple[re.Pattern[str], bool]]" = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        line = line.removeprefix("!").strip().strip("/")
        out, index = "", 0
        while index < len(line):
            if line.startswith("**/", index):
                out, index = out + "(?:.*/)?", index + 3
            elif line.startswith("**", index):
                out, index = out + ".*", index + 2
            elif line[index] == "*":
                out, index = out + "[^/]*", index + 1
            elif line[index] == "?":
                out, index = out + "[^/]", index + 1
            else:
                out, index = out + re.escape(line[index]), index + 1
        rules.append((re.compile(out), negated))
    return rules


def _ignored(rules: "list[tuple[re.Pattern[str], bool]]", relative: str) -> bool:
    """Return whether the context leaves *relative* out: a rule names it or a directory above it."""
    parts_ = relative.split("/")
    prefixes = ["/".join(parts_[: n + 1]) for n in range(len(parts_))]
    excluded = False
    for pattern, negated in rules:
        if any(pattern.fullmatch(prefix) for prefix in prefixes):
            excluded = not negated
    return excluded


def _tracked(root: Path, source: str) -> "list[str]":
    try:
        done = subprocess.run(  # noqa: S603 -- fixed argv
            ["git", "ls-files", "-z", "--", source],  # noqa: S607
            cwd=root,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise InputsError(f"cannot ask git for {source}: {exc}") from exc
    if done.returncode != 0:
        raise InputsError(f"git ls-files {source} failed: {done.stderr.decode(errors='replace')}")
    try:
        listed = done.stdout.decode()
    except UnicodeDecodeError as exc:
        raise InputsError(f"git ls-files {source} lists a name that is not UTF-8") from exc
    return [name for name in listed.split("\0") if name]


def _entry(root: Path, name: str) -> str:
    path = root / name
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            return f"link {name} {path.readlink()}"
        if not stat.S_ISREG(info.st_mode):
            raise InputsError(f"{name} is neither a file nor a link")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise InputsError(f"cannot read {name}: {exc.strerror or exc}") from exc
    return f"file {name} {'755' if info.st_mode & 0o111 else '644'} {digest}"


def _untracked(
    root: Path, source: str, tracked: "set[str]", rules: "list[tuple[re.Pattern[str], bool]]"
) -> "list[str]":
    """Return what Docker would copy from the directory *source* that git does not track."""
    top = root / source
    if not top.is_dir() or top.is_symlink():
        return []
    found: "list[str]" = []
    for here, directories, files in os.walk(top):
        relative = Path(here).relative_to(root).as_posix()
        keep = []
        for name in directories:
            path = f"{relative}/{name}"
            if _ignored(rules, path):
                continue
            if (Path(here) / name).is_symlink():
                files.append(name)
            else:
                keep.append(name)
        directories[:] = keep
        found += [
            f"{relative}/{name}"
            for name in files
            if f"{relative}/{name}" not in tracked and not _ignored(rules, f"{relative}/{name}")
        ]
    return sorted(found)


def _sources_lines(
    root: Path, source: str, rules: "list[tuple[re.Pattern[str], bool]]"
) -> "list[str]":
    source = source.rstrip("/")
    tracked = _tracked(root, source)
    if not tracked:
        raise InputsError(f"COPY {source}: no file of it is tracked by git")
    loose = _untracked(root, source, set(tracked), rules)
    if loose:
        raise InputsError(
            f"COPY {source}: Docker would copy {', '.join(loose[:3])}, which git does not track"
        )
    return [_entry(root, name) for name in tracked if not _ignored(rules, name)]


def _read(root: Path, name: str) -> "str | None":
    try:
        return (root / name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise InputsError(f"cannot read {name}: {exc}") from exc


def image_inputs(target: str, root: Path = ROOT) -> str:
    """Return the text a hash of the image *target* is taken over, one sorted line for each input.

    Raises:
        InputsError: *target* is no stage, a form of the Dockerfile is not one the reader knows
            (``ADD``, ``COPY --from``, a heredoc, a wildcard, a mount that is not a named build
            context), a source has no tracked file, or Docker would copy a file git does not track.
    """
    if target not in {t.name for t in TARGETS}:
        raise InputsError(f"{target} is no image target")
    dockerfile = _read(root, BED_DOCKERFILE)
    if dockerfile is None:
        raise InputsError(f"missing input {BED_DOCKERFILE}")
    ignore = _read(root, _IGNORE_FILE)
    if ignore is None:
        ignore = _read(root, _ROOT_IGNORE_FILE)
    rules = _ignore_rules(ignore or "")
    kept = hashlib.sha256(ignore.encode()).hexdigest() if ignore is not None else "none"
    lines = {
        f"part {target}",
        f"machine {machine_architecture()}",
        f"revision {_revision(target)}",
        f"dockerfile {hashlib.sha256(dockerfile.encode()).hexdigest()}",
        f"dockerignore {kept}",
    }
    for stage in _chain(_stages(dockerfile), target):
        for keyword, rest in stage.lines:
            if keyword == "COPY":
                for source in _copy_sources(rest):
                    lines.update(_sources_lines(root, source, rules))
            elif keyword == "RUN":
                _check_run(rest)
            elif keyword not in _INSTRUCTIONS:
                raise InputsError(f"the reader does not know the instruction {keyword}")
    return "\n".join([_IMAGE_HEADER, *sorted(lines)]) + "\n"


# -- workspaces ------------------------------------------------------------------------------


def _python_version() -> str:
    environment = recipe_environment()
    found = shutil.which("python3", path=environment.get("PATH", ""))
    if found is None:
        raise InputsError("no python3 in the recipe's environment")
    try:
        done = subprocess.run(  # noqa: S603 -- the interpreter the recipe will call
            [found, "--version"],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise InputsError(f"cannot ask python3 for its version: {exc}") from exc
    match = _VERSION.search(done.stdout + done.stderr)
    if done.returncode != 0 or match is None:
        raise InputsError(
            f"python3 --version answered {done.stdout.strip() or done.stderr.strip()!r}"
        )
    return match.group(1)


def workspaces_inputs(group: str, root: Path = ROOT) -> str:
    """Return the text a hash of the workspaces of *group* is taken over.

    Raises:
        InputsError: the group or a file the build reads is missing, or python3 does not answer.
    """
    path = root / zephyr_guests.GUESTS_FILE.relative_to(zephyr_guests.ROOT)
    try:
        table = zephyr_guests.read_table(path)
        if group not in table["groups"]:
            raise InputsError(f"the table has no group {group}")
        recipe = zephyr_guests.workspace_lines(table, [group], root)
    except (zephyr_guests.InputError, zephyr_guests.TableError) as exc:
        raise InputsError(str(exc)) from exc
    part = f"{WORKSPACES}{group}"
    lines = [
        f"part {part}",
        f"machine {machine_architecture()}",
        f"revision {_revision(part)}",
        f"layout {LAYOUT}",
        f"install_root {table['install_root']}",
        f"python {_python_version()}",
        *recipe,
    ]
    return "\n".join([_WORKSPACES_HEADER, *sorted(set(lines))]) + "\n"


def part_tag(part: str, root: Path = ROOT) -> str:
    """Return the tag of *part* for the checkout *root*: ``<part>-<first 32 hex of the key>``.

    Raises:
        InputsError: *part* is not one of :func:`parts`, or its key cannot be computed.
    """
    if part not in parts():
        raise InputsError(f"{part} is no part of the bed's package")
    if part.startswith(WORKSPACES):
        text = workspaces_inputs(part.removeprefix(WORKSPACES), root)
    else:
        text = image_inputs(part, root)
    return f"{part}-{hashlib.sha256(text.encode()).hexdigest()[:_KEY_LENGTH]}"


# -- trust -----------------------------------------------------------------------------------


class Trust(enum.Enum):
    """What is known of a part's signature."""

    SIGNED = "signed"
    """``main`` signed this digest, and the signed content names the tag that was asked for."""
    UNSIGNED = "unsigned"
    """GitHub has no signature for the digest, or the verified content names another tag."""
    UNKNOWN = "unknown"
    """Anything else: a service that did not answer, a signature of another workflow or branch."""


def _no_attestation(done: "subprocess.CompletedProcess[str]") -> bool:
    """Return whether the answer of ``gh api`` for a digest says that it has none."""
    if done.returncode != 0:
        if "HTTP 404" in done.stderr:
            return True
        try:
            return str(json.loads(done.stdout).get("status")) == "404"
        except (ValueError, AttributeError):
            return False
    try:
        document = json.loads(done.stdout)
    except ValueError:
        return False
    return isinstance(document, dict) and document.get("attestations") == []


def _key_of(package: Package, manifest: bytes, tag: str, deadline: float) -> "str | None":
    """Return the tag the signed content *manifest* names, or ``None`` when it names none.

    A workspaces part names it in its manifest; an image in the label of its config blob, which
    is read held to its digest.

    Raises:
        RegistryError: the content cannot be read as it should be.
    """
    try:
        document = json.loads(manifest)
        if tag.startswith(WORKSPACES):
            return document.get("annotations", {}).get(KEY_NAME)
        config = document["config"]
        layer = Layer(config["digest"], config["size"])
    except (ValueError, AttributeError, KeyError, TypeError) as exc:
        raise RegistryError("the manifest is not shaped as a part of this package is") from exc
    chunks: "list[bytes]" = []
    package.read_blob(layer, chunks.append, deadline)
    try:
        labels = json.loads(b"".join(chunks))["config"]["Labels"] or {}
        return labels.get(KEY_NAME)
    except (ValueError, AttributeError, KeyError, TypeError):
        return None


def trust(shell: Shell, package: Package, digest: str, tag: str) -> "tuple[Trust, str]":
    """Return whether ``main`` signed *digest* for *tag*, and the reason in a line.

    The one check, for the lanes and for publishing. The manifest the digest names is held to the
    digest and handed to ``gh attestation verify``, which asks for this project, the workflow file
    :data:`SIGNER`, the source ``refs/heads/main`` and a runner of GitHub's own; then the key the
    content carries is compared with *tag*. ``gh`` gets the token in its environment alone.
    """
    deadline = time.monotonic() + VERIFY_LIMIT_S
    try:
        manifest = package.manifest(digest, deadline)
    except RegistryError as exc:
        return Trust.UNKNOWN, f"the manifest cannot be read: {exc}"
    env = {"GH_TOKEN": package.token} if package.token else None
    with tempfile.TemporaryDirectory(prefix="bed-trust-") as directory:
        path = Path(directory) / "manifest.json"
        path.write_bytes(manifest)
        verify = [
            "gh", "attestation", "verify", str(path),
            "--repo", REPOSITORY,
            "--signer-workflow", SIGNER,
            "--source-ref", SOURCE_REF,
            "--deny-self-hosted-runners",
        ]  # fmt: skip
        try:
            done = shell.run(verify, check=False, timeout_s=VERIFY_LIMIT_S, env=env)
            if done.returncode != 0:
                if done.returncode == TIMED_OUT:
                    return Trust.UNKNOWN, f"gh did not answer within {VERIFY_LIMIT_S} s"
                listed = shell.run(
                    ["gh", "api", f"repos/{REPOSITORY}/attestations/{digest}"],
                    check=False,
                    timeout_s=VERIFY_LIMIT_S,
                    env=env,
                )
                if _no_attestation(listed):
                    return Trust.UNSIGNED, f"GitHub has no signature for {digest}"
                return (
                    Trust.UNKNOWN,
                    f"gh refused {digest} and the list of its signatures does not say none",
                )
        except (BedError, OSError) as exc:
            return Trust.UNKNOWN, f"gh cannot be run: {type(exc).__name__}"
    try:
        named = _key_of(package, manifest, tag, time.monotonic() + VERIFY_LIMIT_S)
    except RegistryError as exc:
        return Trust.UNKNOWN, f"the signed content cannot be read: {exc}"
    if named is None:
        return Trust.UNSIGNED, f"the signed content of {digest} names no {KEY_NAME}"
    if named != tag:
        return Trust.UNSIGNED, f"{digest} was signed for {named}, not for {tag}"
    return Trust.SIGNED, f"{digest} is signed by {SIGNER} on {SOURCE_REF} for {tag}"
