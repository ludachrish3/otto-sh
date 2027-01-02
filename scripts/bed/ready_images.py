"""The names and keys of the bed's ready-made parts: images and the Zephyr workspaces.

One package (:data:`PACKAGE`) holds every part, tagged ``<part>-<key>``. A part is an image target
of ``scripts/bed/image/Dockerfile`` (:data:`runner_bed.TARGETS`) or ``workspaces-<group>`` for
each group a lane of :data:`hosted.RUNNER_LANES` builds products for. The key is a hash over what
decides the content: for an image the Dockerfile, its ignore file and the files its stages
``COPY``; for workspaces the recipe and the versions, SDKs and patches of the group
(``zephyr_guests.workspace_lines``), the install root, the Python and :data:`LAYOUT`. A key that
cannot be computed is an :class:`InputsError`, never a key that leaves an input out.
"""

import argparse
import base64
import contextlib
import dataclasses
import enum
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts.bed import hosted, zephyr_guests
from scripts.bed.base_images import FROM_LINE, machine_architecture
from scripts.bed.registry import Layer, Package, RegistryError
from scripts.bed.runner_bed import (
    BED_DOCKERFILE,
    ROOT,
    TARGETS,
    TIMED_OUT,
    BedError,
    RealShell,
    Shell,
    build_command,
    image_tag,
)

PACKAGE = "ludachrish3/otto-sh-bed"
"""The package, ``owner/name`` below ``ghcr.io``."""
LAYOUT = "1"
"""The layout of the workspaces archive: raised when what the archive holds, or where, changes."""
REVISIONS: "dict[str, int]" = {
    "host": 1,
    "busybox": 1,
    "modules": 1,
    "kmodcov": 1,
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


CREDENTIALS = (
    "GH_TOKEN",
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
    "ACTIONS_ID_TOKEN_REQUEST_URL",
    "ACTIONS_RUNTIME_TOKEN",
    "GITHUB_ENV",
    "GITHUB_PATH",
    "GITHUB_STATE",
    "GITHUB_OUTPUT",
)
"""What a job's environment holds that no build and no recipe is handed: the token, what asks for
a signing identity or a cache, and the files that carry a step's variables, path and outputs to the
steps after it (a script that wrote to them would change what the next steps run). This is no wall:
a hostile process of the same user can still read them from ``/proc`` of the processes above it."""


def take_credentials(environ: "MutableMapping[str, str]") -> "dict[str, str]":
    """Remove every one of :data:`CREDENTIALS` from *environ* and return them, empty when unset.

    The one place that decides what a process hands on: the publishing run, the lane's fetch and
    the child that talks to the registry call it first, so that no command they start has one.
    """
    return {name: environ.pop(name, "") for name in CREDENTIALS}


def package_of(
    environ: "Mapping[str, str]", held: "Mapping[str, str]", address: str = ""
) -> Package:
    """Return the package a run reads (and publishes to) with the login the *held* token gives.

    The user is the run's actor. *address* is the registry's when it is not ghcr.io, else the
    one :data:`ADDRESS_ENV` names.

    Raises:
        BedError: that variable names another machine, which would be sent the token.
    """
    package = Package(PACKAGE, environ.get("GITHUB_ACTOR", ""), held["GH_TOKEN"])
    named = environ.get(ADDRESS_ENV, "")
    if named and not _LOCAL.fullmatch(named):
        raise BedError(f"{ADDRESS_ENV} may name an address of 127.0.0.1 only")
    found = address or named
    return dataclasses.replace(package, address=found) if found else package


def recipe_environment() -> "dict[str, str]":
    """Return the environment the workspaces' recipe runs in, and the key asks Python in.

    ``uv run`` puts its own Python first on ``PATH``, and ``zephyr_build.sh`` calls ``python3``:
    without the virtual environment and its ``bin`` the key and the recipe have one interpreter.
    A job's credentials (:data:`CREDENTIALS`) are not for a recipe.
    """
    environment = dict(os.environ)
    take_credentials(environment)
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
            if "$" in logical:
                raise InputsError(f"the reader does not know a variable in: {logical}")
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


def _ignore_rules(text: str) -> "list[re.Pattern[str]]":
    """Return the rules of a ``.dockerignore``, one pattern for a path each.

    Raises:
        InputsError: a rule uses ``!`` (a re-include), a character class or an escape, which the
            reader does not know and would get wrong in silence.
    """
    rules: "list[re.Pattern[str]]" = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("!") or "[" in line or "\\" in line:
            raise InputsError(f"the reader does not know the form of the ignore rule: {line}")
        line = line.strip("/")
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
        rules.append(re.compile(out))
    return rules


def _ignored(rules: "list[re.Pattern[str]]", relative: str) -> bool:
    """Return whether the context leaves *relative* out: a rule names it or a directory above it."""
    parts_ = relative.split("/")
    prefixes = ["/".join(parts_[: n + 1]) for n in range(len(parts_))]
    return any(pattern.fullmatch(prefix) for pattern in rules for prefix in prefixes)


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
    root: Path, source: str, tracked: "set[str]", rules: "list[re.Pattern[str]]"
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


def _sources_lines(root: Path, source: str, rules: "list[re.Pattern[str]]") -> "list[str]":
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


def _python() -> str:
    """Return the path and the ``major.minor`` of the ``python3`` the recipe will call."""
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
    return f"{found} {match.group(1)}"


def _read_table(root: Path) -> "dict[str, Any]":
    """Return the Zephyr table of the checkout *root*, checked.

    Raises:
        InputsError: the table cannot be read.
    """
    try:
        return zephyr_guests.read_table(
            root / zephyr_guests.GUESTS_FILE.relative_to(zephyr_guests.ROOT)
        )
    except (zephyr_guests.InputError, zephyr_guests.TableError) as exc:
        raise InputsError(str(exc)) from exc


def workspaces_inputs(group: str, root: Path = ROOT) -> str:
    """Return the text a hash of the workspaces of *group* is taken over.

    Raises:
        InputsError: the group or a file the build reads is missing, or python3 does not answer.
    """
    table = _read_table(root)
    if group not in table["groups"]:
        raise InputsError(f"the table has no group {group}")
    try:
        recipe = zephyr_guests.workspace_lines(table, [group], root)
    except zephyr_guests.InputError as exc:
        raise InputsError(str(exc)) from exc
    part = f"{WORKSPACES}{group}"
    lines = [
        f"part {part}",
        f"machine {machine_architecture()}",
        f"revision {_revision(part)}",
        f"layout {LAYOUT}",
        f"install_root {table['install_root']}",
        f"python {_python()}",
        *recipe,
    ]
    return "\n".join([_WORKSPACES_HEADER, *sorted(set(lines))]) + "\n"


def part_inputs(part: str, root: Path = ROOT) -> str:
    """Return the text the key of *part* is taken over.

    Raises:
        InputsError: *part* is not one of :func:`parts`, or its key cannot be computed.
    """
    if part not in parts():
        raise InputsError(f"{part} is no part of the bed's package")
    if part.startswith(WORKSPACES):
        return workspaces_inputs(part.removeprefix(WORKSPACES), root)
    return image_inputs(part, root)


def tag_of(part: str, inputs: str) -> str:
    """Return the tag of *part* for the *inputs* text: ``<part>-<first 32 hex of the key>``."""
    return f"{part}-{hashlib.sha256(inputs.encode()).hexdigest()[:_KEY_LENGTH]}"


def _show_inputs(tag: str, inputs: str) -> None:
    """Print, in a group of the log, the *inputs* that the key in *tag* was made from."""
    print(f"::group::the inputs of {tag}\n{inputs}::endgroup::", flush=True)


def part_tag(part: str, root: Path = ROOT) -> str:
    """Return the tag of *part* for the checkout *root*: ``<part>-<first 32 hex of the key>``.

    Raises:
        InputsError: *part* is not one of :func:`parts`, or its key cannot be computed.
    """
    return tag_of(part, part_inputs(part, root))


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
    """Return whether the answer of ``gh api`` for a digest says that it has none.

    Only two answers say so: status 0 with a JSON object whose ``attestations`` is an empty list,
    and a failed status (not a timeout) whose stdout is the JSON body GitHub sends for a missing
    resource, ``status`` ``"404"`` and ``message`` ``"Not Found"``. Text in stderr alone is not
    enough, and anything else is "cannot tell". A wrong "none" costs little: ``main`` makes the
    part again from its own checkout and the lanes make it themselves meanwhile.
    """
    try:
        document = json.loads(done.stdout)
    except ValueError:
        return False
    if not isinstance(document, dict):
        return False
    if done.returncode == 0:
        return document.get("attestations") == []
    if done.returncode == TIMED_OUT:
        return False
    return document.get("status") == "404" and document.get("message") == "Not Found"


def _check_shape(document: "dict[str, Any]") -> None:
    """Refuse an index, and a manifest with no list of layers."""
    if "manifests" in document or not isinstance(document["layers"], list):
        raise RegistryError("the manifest is not shaped as a part of this package is")


def _key_of(package: Package, manifest: bytes, tag: str, deadline: float) -> "str | None":
    """Return the tag the signed content *manifest* names, or ``None`` when it names none.

    A workspaces part names it in its manifest; an image in the label of its config blob, which
    is read held to its digest.

    Raises:
        RegistryError: the content cannot be read as it should be.
    """
    try:
        document = json.loads(manifest)
        _check_shape(document)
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


# -- the workspaces of a group ---------------------------------------------------------------

RECIPE = "scripts/bed/guests/zephyr_build.sh"
"""The recipe, relative to the checkout: what makes the workspaces and the SDK's host tools."""
PARTS_FILE = ".otto-ready-parts.txt"
"""What the archive lists of its content: the commits of each workspace, the packages of each
virtual environment, so that a red after a new key is explained by comparing two of them."""
_ARCHIVE_TAIL = (".cmake", PARTS_FILE)


def archive_names(table: "dict[str, Any]", group: str, home: "Path | None" = None) -> "list[str]":
    """Return the names, relative to the install root, that the archive of *group* holds.

    The workspaces and the virtual environments of the group's versions, the SDKs they use, the
    CMake registrations and the list of parts: nothing else of a home goes in (git credentials,
    pip's configuration, the build's lock).

    Raises:
        InputsError: *group* is not in the table, or *home* is given and lacks a name.
    """
    if group not in table["groups"]:
        raise InputsError(f"the table has no group {group}")
    versions = zephyr_guests.versions_of(table, [group])
    sdks = zephyr_guests.sdks_of(table, versions)
    names = [
        *(f"zephyrproject-{version}" for version in versions),
        *(f"zephyr-venv-{version}" for version in versions),
        *(f"zephyr-sdk-{sdk}" for sdk in sdks),
        *_ARCHIVE_TAIL,
    ]
    if home is not None:
        missing = [name for name in names if not (home / name).exists()]
        if missing:
            raise InputsError(f"{home} lacks {', '.join(missing)}: the workspaces are not whole")
    return names


def _stream_ok(
    shell: Shell,
    argv: "Sequence[str]",
    *,
    privileged: bool = False,
    environment: "Mapping[str, str] | None" = None,
) -> None:
    """Run *argv* with its output shown as it comes; a status but 0 is a :class:`BedError`."""
    status = shell.stream(argv, privileged=privileged, environment=environment)
    if status != 0:
        raise BedError(f"`{' '.join(argv)}` failed ({status})")


def _make_directory(shell: Shell, path: str) -> None:
    """Make the directory *path* with root's rights, owned by the user that runs this."""
    shell.run(
        ["install", "-d", "-o", str(os.getuid()), "-g", str(os.getgid()), path], privileged=True
    )


def install_packages(shell: Shell) -> None:
    """Install the packages the recipe and the products' builds need (the recipe's own verb).

    Every path to workspaces runs it once, first: one that fetches them and one that makes them.

    Raises:
        BedError: the command fails.
    """
    _stream_ok(shell, ["bash", RECIPE, "packages"], privileged=True)


def make_workspaces(shell: Shell, group: str, root: Path = ROOT) -> None:
    """Make the workspaces, virtual environments and SDKs of *group* under the install root.

    The install root (a fresh runner has none), then the recipe's own verb in
    :func:`recipe_environment`: that environment is the whole one the command gets, since a shell
    adds variables and cannot take one away. The packages come first, from :func:`install_packages`.

    Raises:
        BedError: a command fails.
        InputsError: the table cannot be read.
    """
    install = _read_table(root)["install_root"]
    _make_directory(shell, install)
    _stream_ok(shell, ["bash", RECIPE, "workspaces", group], environment=recipe_environment())


# -- publishing ------------------------------------------------------------------------------

GITHUB_API = "https://api.github.com"
_ARCHIVE_ENV = {"ZSTD_CLEVEL": "3", "ZSTD_NBTHREADS": "0"}
"""A level of 3 and every core: the archive is 3 GB of files that are mostly text and binaries."""
_WEST_ENV = {"WEST_CONFIG_GLOBAL": "/dev/null", "WEST_CONFIG_SYSTEM": "/dev/null"}
_NO_ATTESTATIONS = {"BUILDX_NO_DEFAULT_ATTESTATIONS": "1"}
"""Docker's builder adds a provenance and an SBOM to an image it builds, which makes the pushed
image an index of three manifests and puts untagged versions beside the tag in the package's
page. One image is one single-platform manifest, which :func:`trust` reads the config of."""
_PUSHED = re.compile(r"digest: (sha256:[0-9a-f]{64}) size: \d+")
_PRIVATE_AS_ANSWERED = (401, 403)


class RefusedError(BedError):
    """This run may not publish: the message is the reason, in a line."""


def _run_refusal(environ: "Mapping[str, str]", package: Package) -> str:
    """Return why a run like this one never publishes; nothing is asked for it."""
    if environ.get("GITHUB_REPOSITORY") != REPOSITORY:
        return f"this is not a run of {REPOSITORY}"
    if environ.get("GITHUB_REF") != SOURCE_REF:
        return f"this is not a run of {SOURCE_REF}"
    if not package.token:
        return "there is no token"
    return ""


def refusal(environ: "Mapping[str, str]", package: Package) -> str:
    """Return why this run may not publish, or an empty string when it may.

    The project and the ref come first; then the package. GitHub's metadata of it must say
    ``private`` (a push by a workflow to a name that does not exist makes a public package, and
    that cannot be undone), the manifest of one tag that exists must be readable with the token,
    and the same one must be refused without a login with 401 or 403. Any other answer, a 429
    too, is a refusal: nothing is pushed on a doubt. A 404 counts once
    the client has asked again for a while (``registry.ABSENT_LIMIT_S``).
    """
    reason = _run_refusal(environ, package)
    if reason:
        return reason
    deadline = time.monotonic() + VERIFY_LIMIT_S
    try:
        return _package_refusal(environ.get("GITHUB_API_URL") or GITHUB_API, package, deadline)
    except RegistryError as exc:
        return f"the package cannot be checked: {exc}"


def _package_refusal(api: str, package: Package, deadline: float) -> str:
    owner, _, name = package.name.partition("/")
    url = f"{api.rstrip('/')}/users/{owner}/packages/container/{urllib.parse.quote(name)}"
    status, body = package.get(url, deadline)
    if status != 200:  # noqa: PLR2004 -- HTTP OK
        return f"GitHub answered {status} to the metadata of {package.name}: it may not exist"
    try:
        visibility = json.loads(body).get("visibility")
    except (ValueError, AttributeError):
        return f"GitHub's metadata of {package.name} is not JSON"
    if visibility != "private":
        return f"GitHub says {package.name} is {visibility!r}, not 'private'"
    tags = package.tags(deadline)
    if not tags:
        return f"{package.name} has no tag to read: the set-up by hand comes first"
    with_token = package.manifest_status(tags[0], deadline)
    if with_token != 200:  # noqa: PLR2004 -- HTTP OK
        return f"the token reads {tags[0]} with the answer {with_token}, not 200"
    without = dataclasses.replace(package, user="", token="").manifest_status(tags[0], deadline)
    if without not in _PRIVATE_AS_ANSWERED:
        return f"{tags[0]} is read without a login with the answer {without}: not 401 or 403"
    return ""


def _listing(shell: Shell, table: "dict[str, Any]", group: str, home: Path) -> str:
    """Return the text of :data:`PARTS_FILE`: each workspace's commits, each venv's packages."""
    lines: "list[str]" = []
    for version in zephyr_guests.versions_of(table, [group]):
        workspace, venv = home / f"zephyrproject-{version}", home / f"zephyr-venv-{version}"
        projects = shell.run(
            ["bash", "-c", 'cd "$1" && exec "$2" list -f "$3"', "bash", str(workspace),
             str(venv / "bin" / "west"), "{name} {sha}"],
            env=_WEST_ENV,
        )  # fmt: skip
        packages = shell.run([str(venv / "bin" / "pip"), "freeze"])
        lines += [
            f"# west projects of {workspace.name}",
            *projects.stdout.splitlines(),
            f"# pip freeze of {venv.name}",
            *packages.stdout.splitlines(),
        ]
    return "\n".join(lines) + "\n"


def _qemu_group(table: "dict[str, Any]") -> str:
    """Return the group whose SDK's host tools the ``zephyr`` image holds the qemu of."""
    found = [name for name, row in table["groups"].items() if "qemu_sdk" in row]
    if len(found) != 1:
        raise InputsError(f"the table gives a qemu SDK to {len(found)} groups, not one")
    return found[0]


def _guard(environ: "Mapping[str, str]", package: Package, tag: str) -> None:
    """Refuse to push *tag* unless :func:`refusal` still says it may.

    The check of the start, once more after the build, since the build takes minutes and what it
    checks can change. A moment remains between this check and the push.
    """
    reason = refusal(environ, package)
    if reason:
        raise BedError(f"not pushing {tag}: {reason}")


def _publish_workspaces(
    shell: Shell,
    package: Package,
    group: str,
    tag: str,
    root: Path,
    scratch: Path,
    environ: "Mapping[str, str]",
) -> str:
    table = _read_table(root)
    install_packages(shell)
    make_workspaces(shell, group, root)
    home = Path(table["install_root"])
    listing = _listing(shell, table, group, home)
    (home / PARTS_FILE).write_text(listing, encoding="utf-8")
    print(f"=== what {tag} holds ===\n{listing}", flush=True)
    names = archive_names(table, group, home)
    archive = scratch / f"{tag}.tar.zst"
    shell.run(["tar", "--zstd", "-cf", str(archive), "-C", str(home), *names], env=_ARCHIVE_ENV)
    _guard(environ, package, tag)
    return package.push_file(tag, archive, {KEY_NAME: tag})


def _docker_config(package: Package, scratch: Path) -> Path:
    """Write the login of *package* into a Docker configuration directory of its own.

    The token is in that file, which only this user reads and which goes with *scratch*: never
    in an argument list and never in ``~/.docker/config.json``.
    """
    directory = scratch / "docker"
    directory.mkdir(mode=0o700)
    host = urllib.parse.urlsplit(package.address).netloc
    pair = base64.b64encode(f"{package.user or 'token'}:{package.token}".encode()).decode()
    descriptor = os.open(directory / "config.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({"auths": {host: {"auth": pair}}}, handle)
    return directory


def _made_for(package: Package, digest: str, tag: str) -> None:
    """Refuse *digest*, the one a push gave, unless its content names the whole *tag*.

    The manifest is read by the digest (never the tag) and read as :func:`trust` reads it: an index
    or any other shape is an error, and an image whose label is not *tag* is refused.

    Raises:
        BedError: the content names another tag, or none.
        RegistryError: the content is not shaped as a part of this package is.
    """
    deadline = time.monotonic() + VERIFY_LIMIT_S
    named = _key_of(package, package.manifest(digest, deadline), tag, deadline)
    if named != tag:
        raise BedError(f"{digest} was pushed for {tag} and names {named!r}")


def _publish_image(
    shell: Shell,
    package: Package,
    part: str,
    tag: str,
    root: Path,
    scratch: Path,
    environ: "Mapping[str, str]",
) -> str:
    target = next(t for t in TARGETS if t.name == part)
    firmware = None
    if target.firmware:
        firmware = scratch / "firmware"
        group = _qemu_group(_read_table(root))
        _stream_ok(shell, ["bash", RECIPE, "hosttools", group, str(firmware)])
    _stream_ok(
        shell,
        build_command(target, firmware, {KEY_NAME: tag}),
        environment={**os.environ, **_NO_ATTESTATIONS},
    )
    local = image_tag(target)
    packages = shell.run(["docker", "run", "--rm", local, "dpkg-query", "-W"]).stdout
    print(f"=== the packages of {tag} ===\n{packages}", flush=True)
    remote = f"{urllib.parse.urlsplit(package.address).netloc}/{package.name}:{tag}"
    shell.run(["docker", "tag", local, remote])
    _guard(environ, package, tag)
    config = _docker_config(package, scratch)
    pushed = shell.run(["docker", "--config", str(config), "push", remote]).stdout
    print(pushed, flush=True)
    found = _PUSHED.findall(pushed)
    if not found:
        raise BedError(f"docker push of {tag} did not say the digest it made")
    _made_for(package, found[-1], tag)
    return found[-1]


def _published(shell: Shell, package: Package, tag: str) -> bool:
    """Return whether the package holds *tag*, signed by ``main``, and say what was found.

    Raises:
        BedError: the registry does not say whether the tag is there, or it is and its signature
            cannot be checked.
    """
    try:
        present = package.digest_of(tag, time.monotonic() + VERIFY_LIMIT_S)
    except RegistryError as exc:
        raise BedError(f"whether {tag} is published cannot be told: {exc}") from exc
    if present is None:
        return False
    verdict, reason = trust(shell, package, present, tag)
    if verdict is Trust.UNKNOWN:
        raise BedError(f"{tag} is left as it is: {reason}")
    signed = verdict is Trust.SIGNED
    print(f"{tag}: {'published already; ' if signed else ''}{reason}", flush=True)
    return signed


def publish(
    shell: Shell,
    package: Package,
    part: str,
    root: Path = ROOT,
    *,
    environ: "Mapping[str, str]",
) -> str:
    """Make and push *part* unless the package holds it, signed by ``main``; return the digest.

    The digest is the one of this run's own upload (the manifest's hash for an archive, the line
    of ``docker push`` for an image), never one looked up by the tag, which is what the run signs.
    An empty string means the part was there and is signed. A part with no signature at all, or
    signed for another tag, is made again under its tag; one whose signature cannot be checked
    is left as it is and is an error. *environ* is what :func:`refusal` reads. That check comes
    after the first look at the tag, since a part that is there needs no permission to push, and
    again right before the upload. Once the package has answered it, the tag is looked for a
    second time: the first look may have been told, wrongly, that there is none.

    Raises:
        InputsError: the key cannot be computed.
        RefusedError: this run may not publish.
        BedError: a command fails, or a signature cannot be checked.
        RegistryError: the registry does not answer as it should.
    """
    reason = _run_refusal(environ, package)
    if reason:
        raise RefusedError(reason)
    inputs = part_inputs(part, root)
    tag = tag_of(part, inputs)
    _show_inputs(tag, inputs)
    if _published(shell, package, tag):
        return ""
    reason = refusal(environ, package)
    if reason:
        raise RefusedError(reason)
    if _published(shell, package, tag):
        return ""
    print(f"{tag}: making it", flush=True)
    with tempfile.TemporaryDirectory(prefix="bed-publish-") as directory:
        scratch = Path(directory)
        if part.startswith(WORKSPACES):
            return _publish_workspaces(
                shell, package, part.removeprefix(WORKSPACES), tag, root, scratch, environ
            )
        return _publish_image(shell, package, part, tag, root, scratch, environ)


# -- fetching in a lane ----------------------------------------------------------------------

WORKSPACES_LIMIT_S = 300
"""All that fetching the workspaces may take, the registry's questions and the check of the
signature included. With :data:`IMAGES_LIMIT_S` it is the 8 minutes a lane's limits grow by."""
IMAGES_LIMIT_S = 180
"""All that fetching the images of a bed may take, together."""
MARGIN_S = 10
"""What is kept of the limit for what follows a child, and the least time that a child is worth
starting for: with less than twice this left, nothing is fetched."""
ADDRESS_ENV = "BED_REGISTRY_ADDRESS"
"""The registry's address in a test whose child is a real process: one of 127.0.0.1, no other."""
_LOCAL = re.compile(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}")
_MODULE = "scripts.bed.ready_images"
_NEW_PREFIX = ".otto-ready-"
_SUMMARY_LINE = 200
_SAID = re.compile(r"^ready_images: [^:]+: ")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")


class FetchError(BedError):
    """A part that is not taken from the package: the message is the reason, in a line."""


def say(part: str, how: str) -> None:
    """Say what became of *part* in one line: on stdout and in the step's summary, if it has one."""
    line = f"{part}: {' '.join(how.split())[:_SUMMARY_LINE]}"
    print(line, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with contextlib.suppress(OSError), Path(summary).open("a", encoding="utf-8") as handle:
            handle.write(f"- {line}\n")


def _last_line(done: "subprocess.CompletedProcess[str]") -> str:
    """Return the last line of what a child said, its errors first."""
    for text in (done.stderr, done.stdout):
        lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
        if lines:
            return _SAID.sub("", lines[-1])
    return f"it ended with status {done.returncode} and said nothing"


def _run_child(
    shell: Shell, part: str, directory: Path, token: str, deadline: float
) -> "subprocess.CompletedProcess[str]":
    """Run ``fetch PART DIRECTORY`` in a child that ends, with all it started, by the *deadline*.

    So a stream that trickles, a ``tar`` that waits and a connection that hangs all end. The limit
    is what is left less :data:`MARGIN_S`. The child has the token in its environment and nowhere
    else.

    Raises:
        FetchError: not enough time is left, the limit ran out, or the child failed.
    """
    left = deadline - time.monotonic()
    if left < 2 * MARGIN_S:
        raise FetchError(f"the limit for fetching has {max(left, 0):.0f} s left: too little")
    limit = int(left) - MARGIN_S
    done = shell.run(
        [sys.executable, "-m", _MODULE, "fetch", part, str(directory)],
        check=False,
        timeout_s=limit,
        end_all=True,
        env={"GH_TOKEN": token} if token else None,
    )
    if done.stdout:
        print(done.stdout, end="", flush=True)
    if done.stderr:
        print(done.stderr, end="", file=sys.stderr, flush=True)
    if done.returncode == TIMED_OUT:
        raise FetchError(f"the limit for fetching ran out after {limit} s")
    if done.returncode != 0:
        raise FetchError(_last_line(done))
    return done


def _check_whole(directory: Path, names: "list[str]") -> None:
    """Refuse *directory* unless its names are exactly *names*.

    Each is a real directory, but the list of parts, which is a file.

    Raises:
        FetchError: a name is missing, one is extra, or one is of the wrong kind.
    """
    found = {entry.name for entry in directory.iterdir()}
    extra, missing = sorted(found - set(names)), sorted(set(names) - found)
    if extra:
        raise FetchError(f"the archive holds {', '.join(extra)}, which it must not")
    if missing:
        raise FetchError(f"the archive lacks {', '.join(missing)}")
    for name in names:
        entry = directory / name
        whole = entry.is_file() if name == PARTS_FILE else entry.is_dir()
        if entry.is_symlink() or not whole:
            kind = "file" if name == PARTS_FILE else "directory"
            raise FetchError(f"{name} of the archive is not a {kind}")


def workspaces(
    shell: Shell, package: Package, group: str, root: Path = ROOT, *, limit_s: "float | None" = None
) -> bool:
    """Fetch the workspaces of *group* into the install root; return whether they were.

    Nothing is fetched when the install root exists already: it is the installer's. Otherwise
    a new directory beside it (made with root's rights, owned by the user) takes what a child
    unpacks (:func:`fetch`); only when its names are the archive's exactly is it renamed to the
    install root, in one step. In every other case it is removed first, the reason is said in one
    line, and ``False`` is returned: the caller makes the workspaces. Nothing here is an error.
    """
    part = f"{WORKSPACES}{group}"
    deadline = time.monotonic() + (WORKSPACES_LIMIT_S if limit_s is None else limit_s)
    new: "Path | None" = None
    try:
        table = _read_table(root)
        names = archive_names(table, group)
        install = Path(table["install_root"])
        if install.exists():
            raise FetchError("the install root exists already: it is the installer's")
        new = install.parent / f"{_NEW_PREFIX}{secrets.token_hex(6)}"
        _make_directory(shell, str(new))
        _run_child(shell, part, new, package.token, deadline)
        _check_whole(new, names)
        shell.run(["mv", "-T", str(new), str(install)], privileged=True)
    except (BedError, OSError) as exc:
        left = ""
        if new is not None:
            removed = shell.run(["rm", "-rf", str(new)], check=False, privileged=True)
            left = "" if removed.returncode == 0 else f" ({new} is left behind)"
        say(part, f"made here{left}: {exc}")
        return False
    say(part, "fetched")
    return True


def prepare_workspaces(shell: Shell, package: Package, group: str, root: Path = ROOT) -> None:
    """Have the workspaces of *group* where the tests look for them: fetched, or made here.

    The packages come first in every case. After either, ``<install root>/build`` exists and is
    the user's.

    Raises:
        BedError: a command that makes them here fails, which is red as it always was.
        InputsError: the table cannot be read.
    """
    install_packages(shell)
    if not workspaces(shell, package, group, root):
        make_workspaces(shell, group, root)
    build = f"{_read_table(root)['install_root']}/build"
    _make_directory(shell, build)


def fetch_image(shell: Shell, target: str, token: str, deadline: float) -> "str | None":
    """Fetch the image of *target*; return its ID, or ``None`` and one line that says why.

    The child (:func:`fetch`) does everything that talks to a server and gets the token in its
    environment alone. The parent makes the directory the child's login is written into, and
    removes it, so that a child that is killed leaves no login behind. *deadline* is one
    ``time.monotonic()`` value for all the images of a bed.
    """
    try:
        with tempfile.TemporaryDirectory(prefix="bed-fetch-") as directory:
            done = _run_child(shell, target, Path(directory), token, deadline)
        lines = done.stdout.strip().splitlines()
        found = lines[-1].strip() if lines else ""
        if not _IMAGE_ID.fullmatch(found):
            raise FetchError("the child gave no image ID")
    except (BedError, OSError) as exc:
        say(target, f"made here: {exc}")
        return None
    say(target, f"fetched {found}")
    return found


def _extract(package: Package, layer: Layer, directory: Path, deadline: float) -> None:
    """Stream *layer* into ``tar`` unpacking in *directory*; the hash is checked as it goes."""
    tar = subprocess.Popen(  # noqa: S603 -- fixed argv
        ["tar", "--zstd", "--no-same-owner", "-xf", "-", "-C", str(directory)],  # noqa: S607
        stdin=subprocess.PIPE,
    )
    stdin = tar.stdin
    assert stdin is not None  # noqa: S101 -- Popen made the pipe
    try:
        package.read_blob(layer, stdin.write, deadline)
    except BaseException:
        tar.kill()
        raise
    finally:
        with contextlib.suppress(OSError):  # tar's status says what a closed pipe means
            stdin.close()
        status = tar.wait()
    if status != 0:
        raise FetchError(f"tar could not unpack the archive (status {status})")


def _pull_image(shell: Shell, package: Package, digest: str, directory: Path) -> str:
    """Pull the image *digest* names, by that digest, and return its ID.

    The login is the one file :func:`_docker_config` writes into *directory* (a directory of the
    parent's, which removes it with the child gone): ``docker login`` would write the same file
    and ask for the token on its standard input, one more command for no more safety.
    """
    host = urllib.parse.urlsplit(package.address).netloc
    ref = f"{host}/{package.name}@{digest}"
    config = _docker_config(package, directory)
    pulled = shell.run(
        ["docker", "--config", str(config), "pull", "--quiet", ref],
        check=False,
        timeout_s=IMAGES_LIMIT_S,
    )
    if pulled.returncode != 0:
        raise FetchError(
            f"docker pull of {digest} failed ({pulled.returncode}): {_last_line(pulled)}"
        )
    found = shell.run(["docker", "image", "inspect", "--format", "{{.Id}}", ref]).stdout.strip()
    if not _IMAGE_ID.fullmatch(found):
        raise FetchError(f"docker image inspect gave no ID for {ref}")
    return found


def fetch(shell: Shell, package: Package, part: str, directory: Path, root: Path = ROOT) -> None:
    """Take *part* of the package: the work of the child of a lane.

    The key, the digest of its tag, :func:`trust` and then the content: workspaces are unpacked
    into *directory*; an image is pulled by its digest (*directory* holds the login) and its ID
    is the last line printed. A tag the package does not have is the one case that is no failure of
    a service, and the inputs the key was made from are printed in a log group, so that a lane that
    computed another key than ``main`` can be explained.

    Raises:
        FetchError: the part is not there or is not signed for this key.
        InputsError: the key cannot be computed.
        RegistryError: the registry does not answer as it should.
        BedError: a command fails.
    """
    inputs = part_inputs(part, root)
    tag = tag_of(part, inputs)
    digest = package.digest_of(tag, time.monotonic() + VERIFY_LIMIT_S)
    if digest is None:
        _show_inputs(tag, inputs)
        raise FetchError(f"the package has no {tag}")
    verdict, reason = trust(shell, package, digest, tag)
    if verdict is not Trust.SIGNED:
        raise FetchError(f"{tag} is not taken: {reason}")
    if part.startswith(WORKSPACES):
        layer = package.only_layer(digest, time.monotonic() + VERIFY_LIMIT_S)
        _extract(package, layer, directory, time.monotonic() + WORKSPACES_LIMIT_S)
    else:
        print(_pull_image(shell, package, digest, directory), flush=True)


def main(
    argv: "Sequence[str] | None" = None,
    *,
    shell: "Shell | None" = None,
    environ: "MutableMapping[str, str] | None" = None,
    root: Path = ROOT,
    address: str = "",
) -> int:
    """Run ``publish PART``, ``workspaces GROUP`` or ``fetch PART DIRECTORY``.

    Returns 0, or 1 with one line on stderr for a refusal or a failure. Every one of
    :data:`CREDENTIALS` is taken out of the environment first (the token is kept in the package,
    the output file's name to write the digest with), so no build and no script it starts is
    handed any. *address* is the registry's, when it is not :class:`Package`'s own (or the one
    :data:`ADDRESS_ENV` names). ``workspaces`` has the group's workspaces where the tests look for
    them, fetched or made here; ``fetch`` is its child, which does all that talks to a server. A
    digest that ``publish`` made is written to the output file, for the step that signs it.
    """
    parser = argparse.ArgumentParser(prog="ready_images", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("publish").add_argument("part")
    sub.add_parser("workspaces").add_argument("group")
    fetching = sub.add_parser("fetch")
    fetching.add_argument("part")
    fetching.add_argument("directory", type=Path)
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    held = take_credentials(env)
    what = f"{WORKSPACES}{args.group}" if args.command == "workspaces" else args.part
    try:
        package = package_of(env, held, address)
        if what not in parts():
            raise InputsError(f"{what} is no part of the bed's package")
        if args.command == "workspaces":
            prepare_workspaces(shell or RealShell(), package, args.group, root)
            return 0
        if args.command == "fetch":
            fetch(shell or RealShell(), package, what, args.directory, root)
            return 0
        digest = publish(shell or RealShell(), package, what, root, environ=env)
    except RefusedError as exc:
        print(f"ready_images: not publishing {what}: {exc}", file=sys.stderr)
        return 1
    except (BedError, RegistryError, OSError) as exc:
        print(f"ready_images: {what}: {exc}", file=sys.stderr)
        return 1
    if digest and held["GITHUB_OUTPUT"]:
        with Path(held["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as handle:
            handle.write(f"digest={digest}\n")
    return 0


if __name__ == "__main__":
    # Run as a script this module is `__main__`, and a BedError raised by the modules it imports
    # is not `__main__.BedError`: `main` is the imported one (as in runner_bed).
    from scripts.bed.ready_images import main as _main

    sys.exit(_main())
