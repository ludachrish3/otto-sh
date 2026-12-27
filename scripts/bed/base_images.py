"""The hosted bed's base images, kept as a registry's store so Docker Hub is not asked each run.

The names are read where they are already decided: ``images`` of every host in ``hosts.json``
and the base of each Dockerfile the bed builds (``scripts/bed/image/Dockerfile`` and
``tests/project_ctr/docker/Dockerfile``), plus the registry image that serves the store. They are
kept as a store, not as ``docker save`` files, because a saved image loses the digest that the
Dockerfiles name their base by and Docker then asks Docker Hub again.

What the store holds for a name is what a pull on this machine asks for: the manifest by tag or
digest, and when that is an index its image for this machine's platform and every attestation
manifest that refers to that image, each with its config and layers. The attestation is
included because the Docker of a bed container (the containerd image store) fetches it after
the image, and a store without it sends that Docker back to Docker Hub. The registry image is
loaded from ``registry.tar``, never pulled through the mirror, so it is in ``names`` (the cache
key) and not in the store.

Run it as ``python -m scripts.bed.base_images``:

``names``
    Every name, sorted, one a line. The cache key is the hash of this text.
``fill --out DIR``
    ``DIR`` is new or empty. A pull-through registry fills ``DIR/store`` as each name is walked
    with ``curl``; the registry image is saved to ``DIR/registry.tar``; ``DIR/images.txt`` is
    written last, so a cut-off fill is never complete. The first request that fails stops it,
    naming the image and the digest.
``verify --dir DIR``
    ``DIR/images.txt`` is ``names``, ``DIR/registry.tar`` is there, and the store holds, with the
    right bytes (each manifest, attestation, config and layer is hashed against its digest) and
    the links the registry needs to serve them, every digest the walk of each name wants.

``runner_bed up --images DIR`` serves the store with :func:`serve`, which changes the runner's
Docker configuration and restarts Docker: it is for a runner, not a workstation.
:func:`check_registry_log` then reads what the registry answered.
"""

import argparse
import hashlib
import ipaddress
import json
import os
import platform
import re
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from otto.utils import WaitTimeoutError, wait_for
from scripts.bed import hosts as hosts_table
from scripts.bed.runner_bed import (
    BED_DOCKERFILE,
    DAEMON_JSON,
    MIRROR_PORT,
    REGISTRY_CONTAINER,
    ROOT,
    BedError,
    RealShell,
    Shell,
    networks,
)

REGISTRY = "registry:3.1.5@sha256:b16f50434f3fc0f545c4b340b166b0d80f229c027859729bff1407396d006586"
"""The registry image, pinned by tag and digest: what the store is filled and served with."""
LOCAL_REGISTRY = "bed-registry"
"""The name the saved registry image has once loaded: ``--pull never`` finds it by this."""
WARM_CONTAINER = "otto-bed-warm"
"""The pull-through registry of a fill."""
DOCKERFILES = (
    ROOT / BED_DOCKERFILE,
    ROOT / "tests" / "project_ctr" / "docker" / "Dockerfile",
)
"""The Dockerfiles the bed builds, whose bases are names."""
NAMES_FILE = "images.txt"
STORE = "store"
REGISTRY_TAR = "registry.tar"
UPSTREAM = "https://registry-1.docker.io"
READY_TIMEOUT_S = 60
"""How long a registry may take to answer after it starts, and the store to be whole on disk."""
PROBE_LIMIT_S = 5
MANIFEST_LIMIT_S = 30
BLOB_LIMIT_S = 300
"""How long one ``curl`` may run: a probe, a manifest, a layer."""
ATTESTATION_ANNOTATION = "vnd.docker.reference.digest"
"""What an attestation manifest of an index says: the digest of the image it is about."""
MANIFEST_ACCEPT = (
    "application/vnd.oci.image.index.v1+json,"
    "application/vnd.oci.image.manifest.v1+json,"
    "application/vnd.docker.distribution.manifest.list.v2+json,"
    "application/vnd.docker.distribution.manifest.v2+json"
)
"""What a pull asks of a registry, so a check sees what a pull would."""

_FROM = re.compile(r"^FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?\s*$", re.IGNORECASE)
_ARG = re.compile(r"^ARG\s+(\w+)=(\S*)\s*$", re.IGNORECASE)
_VARIABLE = re.compile(r"\$\{(\w+)\}|\$(\w+)")


def dockerfile_bases(text: str) -> "list[str]":
    """Return the bases of the Dockerfile *text*, in order, as names.

    A ``FROM`` of an earlier stage is not a base, and ``${NAME}`` is the default of the ``ARG``
    before the first ``FROM``.

    Raises:
        BedError: A base names an argument that has no default.
    """
    defaults: "dict[str, str]" = {}
    stages: "set[str]" = set()
    bases: "list[str]" = []

    def resolved(word: str) -> str:
        def one(found: "re.Match[str]") -> str:
            key = found.group(1) or found.group(2)
            if key not in defaults:
                raise BedError(f"the base {word} names the argument {key}, which has no default")
            return defaults[key]

        return _VARIABLE.sub(one, word)

    for line in text.splitlines():
        arg = _ARG.match(line.strip())
        if arg and not stages and not bases:
            defaults[arg.group(1)] = arg.group(2)
            continue
        found = _FROM.match(line.strip())
        if not found:
            if line.strip().upper().startswith("FROM"):
                raise BedError(f"cannot read the base in the Dockerfile line: {line.strip()}")
            continue
        base = resolved(found.group(1))
        if base.lower() not in stages and base != "scratch":
            bases.append(base)
        if found.group(2):
            stages.add(found.group(2).lower())
        else:
            stages.add("")
    return bases


def names(table: "Mapping[str, Any] | None" = None) -> "list[str]":
    """Return every name the hosted bed takes from Docker Hub, sorted, the registry included."""
    table = table if table is not None else hosts_table.read_hosts()
    found = {REGISTRY}
    for row in table["host"].values():
        found.update(row.get("images", []))
    for dockerfile in DOCKERFILES:
        found.update(dockerfile_bases(dockerfile.read_text(encoding="utf-8")))
    return sorted(found)


def split_name(name: str) -> "tuple[str, str, str]":
    """Return the repository a name lives in on Docker Hub, its tag and its digest.

    The tag and the digest are empty when the name has none; a bare repository is ``library/``'s.

    Raises:
        BedError: The name is of another registry.
    """
    path, _, digest = name.partition("@")
    head, slash, _ = path.partition("/")
    if slash and ("." in head or ":" in head or head == "localhost"):
        raise BedError(f"{name} is not a Docker Hub name: the mirror serves Docker Hub alone")
    repository, _, tag = path.rpartition(":") if ":" in path.rsplit("/", 1)[-1] else (path, "", "")
    if "/" not in repository:
        repository = f"library/{repository}"
    return repository, tag, digest


def repository_and_reference(name: str) -> "tuple[str, str]":
    """Return the repository of *name* and what a pull asks it for: the digest, else the tag."""
    repository, tag, digest = split_name(name)
    return repository, digest or tag or "latest"


def machine_architecture() -> str:
    """Return the image architecture of this machine: ``amd64`` or ``arm64``.

    Raises:
        BedError: The machine is neither.
    """
    machine = platform.machine().lower()
    found = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine)
    if found is None:
        raise BedError(f"no base images for the machine type {machine}")
    return found


def mirrored(table: "Mapping[str, Any] | None" = None) -> "list[str]":
    """Return the names the store holds: every name but the registry image."""
    return [name for name in names(table) if name != REGISTRY]


def wanted_children(index: "Mapping[str, Any]", architecture: str, name: str) -> "list[str]":
    """Return the digests of the children of *index* that a pull on *architecture* fetches.

    That is the image of linux/*architecture* and every attestation manifest that refers to it:
    the one decision of which children a store holds, for the fill and the verify alike.

    Raises:
        BedError: The index has no image for the platform.
    """
    children = index["manifests"]
    images = [
        child
        for child in children
        if child.get("platform", {}).get("os") == "linux"
        and child.get("platform", {}).get("architecture") == architecture
    ]
    if not images:
        raise BedError(f"{name}: the index has no image for linux/{architecture}")
    digests = {child["digest"] for child in images}
    attestations = [
        child
        for child in children
        if child.get("annotations", {}).get(ATTESTATION_ANNOTATION) in digests
    ]
    return [child["digest"] for child in (*images, *attestations)]


def walk(
    reference: str,
    manifest: "Callable[[str], tuple[str, Mapping[str, Any]] | None]",
    blob: "Callable[[str], None]",
    *,
    architecture: str,
    name: str,
) -> None:
    """Visit what a pull of *reference* fetches: its manifests, then each one's config and layers.

    *manifest* returns a reference's digest and parsed manifest, or ``None`` when it is absent
    (the walk goes no deeper there); *blob* is called with each config and layer digest.
    """
    got = manifest(reference)
    if got is None:
        return
    document = got[1]
    if "manifests" not in document and not (
        isinstance(document.get("config"), dict) and isinstance(document.get("layers"), list)
    ):
        raise BedError(f"{name}: {reference} is neither an index nor an image manifest")
    if "manifests" in document:
        for child in wanted_children(document, architecture, name):
            walk(child, manifest, blob, architecture=architecture, name=name)
        return
    for entry in (document["config"], *document["layers"]):
        blob(entry["digest"])


def _hex(digest: str) -> str:
    algorithm, _, value = digest.partition(":")
    if algorithm != "sha256" or not value:
        raise BedError(f"{digest} is not a sha256 digest")
    return value


def _blob_path(directory: Path, digest: str) -> Path:
    value = _hex(digest)
    return directory / STORE / "docker/registry/v2/blobs/sha256" / value[:2] / value / "data"


def _repository_dir(directory: Path, repository: str) -> Path:
    return directory / STORE / "docker/registry/v2/repositories" / repository


def _link_problem(link: Path, digest: str) -> str:
    """Return what is wrong with the repository link *link*, which stands for *digest*."""
    try:
        return "" if link.read_bytes() == digest.encode() else "linked to another"
    except OSError:
        return "not linked"


def _blob_problem(directory: Path, digest: str) -> str:
    """Return what is wrong with the blob *digest* in the store, or an empty string."""
    path = _blob_path(directory, digest)
    if not path.is_file():
        return "missing"
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(chunk)
    return "" if hasher.hexdigest() == _hex(digest) else "corrupt"


def absent(directory: Path, table: "Mapping[str, Any] | None" = None) -> "list[str]":
    """Return what the store in *directory* lacks of the walk of every name, each as a line.

    A manifest or blob is lacking when its file is missing or does not hash to its digest; a
    manifest or layer, also, when the repository holds no link to it.
    """
    architecture = machine_architecture()
    found: "list[str]" = []
    for name in mirrored(table):
        repository, reference = repository_and_reference(name)
        home = _repository_dir(directory, repository)

        def manifest(
            ref: str, name: str = name, home: Path = home
        ) -> "tuple[str, Mapping[str, Any]] | None":
            digest = ref
            if not ref.startswith("sha256:"):
                try:
                    digest = (home / "_manifests/tags" / ref / "current/link").read_bytes().decode()
                except (OSError, UnicodeDecodeError):
                    digest = ""
                if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                    found.append(f"{name}: the tag {ref} is not linked")
                    return None
            problem = _blob_problem(directory, digest)
            if problem:
                found.append(f"{name}: {digest} ({problem})")
                return None
            link = home / "_manifests/revisions/sha256" / _hex(digest) / "link"
            if _link_problem(link, digest):
                found.append(f"{name}: {digest} (not linked in {home.name})")
            try:
                return digest, json.loads(_blob_path(directory, digest).read_text("utf-8"))
            except ValueError:
                found.append(f"{name}: {digest} (not a manifest)")
                return None

        def blob(digest: str, name: str = name, home: Path = home) -> None:
            problem = _blob_problem(directory, digest)
            if problem:
                found.append(f"{name}: {digest} ({problem})")
            elif _link_problem(home / "_layers/sha256" / _hex(digest) / "link", digest):
                found.append(f"{name}: {digest} (not linked in {home.name})")

        walk(reference, manifest, blob, architecture=architecture, name=name)
    return list(dict.fromkeys(found))


def verify(directory: Path, table: "Mapping[str, Any] | None" = None) -> None:
    """Refuse a directory that is not a whole fill of this checkout's names.

    Raises:
        BedError: ``images.txt`` is missing or differs from :func:`names`, the registry image is
            missing, or the store lacks a digest of some name's walk; the message names them.
    """
    wanted = names(table)
    listed = directory / NAMES_FILE
    if not listed.is_file():
        raise BedError(f"{listed} is missing: the fill did not finish")
    if listed.read_text(encoding="utf-8").split() != wanted:
        raise BedError(f"{listed} does not list the names of this checkout: {' '.join(wanted)}")
    if not (directory / REGISTRY_TAR).is_file():
        raise BedError(f"{directory / REGISTRY_TAR} is missing")
    lacking = absent(directory, table)
    if lacking:
        raise BedError(f"the store in {directory} lacks:\n" + "\n".join(lacking))


def _registry_answers(shell: Shell) -> bool:
    """Ask the registry on this machine once whether it answers."""
    done = shell.run(
        [
            "curl",
            "-sf",
            "--max-time",
            str(PROBE_LIMIT_S),
            "-o",
            "/dev/null",
            f"http://127.0.0.1:{MIRROR_PORT}/v2/",
        ],
        check=False,
        timeout_s=PROBE_LIMIT_S + 5,
    )
    return done.returncode == 0


def _wait_for_registry(shell: Shell, poll_s: float) -> None:
    """Wait until the registry on this machine answers, one probe a poll."""
    url = f"http://127.0.0.1:{MIRROR_PORT}/v2/"

    try:
        wait_for(
            lambda: _registry_answers(shell),
            READY_TIMEOUT_S,
            interval=poll_s,
            on_timeout=f"{url} did not answer within {READY_TIMEOUT_S} s",
        )
    except WaitTimeoutError as exc:
        raise BedError(str(exc)) from exc


def _manifest_fetcher(
    shell: Shell, name: str, repository: str
) -> "Callable[[str], tuple[str, Mapping[str, Any]]]":
    """Return the function that gets a manifest of *name* from the registry on this machine.

    It returns the manifest's digest and parsed document, and raises :class:`BedError` naming
    the image and the digest or tag when the registry does not answer.
    """

    def manifest(ref: str) -> "tuple[str, Mapping[str, Any]]":
        url = f"http://127.0.0.1:{MIRROR_PORT}/v2/{repository}/manifests/{ref}"
        done = shell.run(
            [
                "curl",
                "-sf",
                "--max-time",
                str(MANIFEST_LIMIT_S),
                "-H",
                f"Accept: {MANIFEST_ACCEPT}",
                url,
            ],
            check=False,
            timeout_s=MANIFEST_LIMIT_S + 5,
        )
        if done.returncode != 0:
            raise BedError(f"{name}: no manifest {ref} ({url})")
        try:
            document = json.loads(done.stdout)
        except ValueError as exc:
            raise BedError(f"{name}: the manifest {ref} is not JSON ({url})") from exc
        digest = "sha256:" + hashlib.sha256(done.stdout.encode("utf-8")).hexdigest()
        if ref.startswith("sha256:") and ref != digest:
            raise BedError(f"{name}: the manifest asked for as {ref} hashes to {digest} ({url})")
        return digest, document

    return manifest


def fill(
    shell: Shell, out: Path, *, table: "Mapping[str, Any] | None" = None, poll_s: float = 1
) -> None:
    """Fill *out* with the registry image and a store of every name; see the module docstring.

    Raises:
        BedError: *out* is not empty, or a request fails (the first one stops the fill, naming
            the image and the digest), or the store is not whole on disk within
            :data:`READY_TIMEOUT_S` after the last request.
    """
    if out.exists() and any(out.iterdir()):
        raise BedError(f"{out} is not empty: a fill needs a new directory")
    wanted = mirrored(table)
    architecture = machine_architecture()
    store = out / STORE
    store.mkdir(parents=True, exist_ok=True)
    shell.run(["docker", "pull", "-q", REGISTRY])
    shell.run(["docker", "tag", REGISTRY, LOCAL_REGISTRY])
    shell.run(["docker", "save", "-o", str(out / REGISTRY_TAR), LOCAL_REGISTRY])
    started = False
    try:
        shell.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                WARM_CONTAINER,
                "-p",
                f"127.0.0.1:{MIRROR_PORT}:5000",
                "-v",
                f"{store.resolve()}:/var/lib/registry",
                "-e",
                f"REGISTRY_PROXY_REMOTEURL={UPSTREAM}",
                LOCAL_REGISTRY,
            ]
        )
        started = True
        _wait_for_registry(shell, poll_s)
        for name in wanted:
            repository, reference = repository_and_reference(name)

            def blob(digest: str, name: str = name, repository: str = repository) -> None:
                url = f"http://127.0.0.1:{MIRROR_PORT}/v2/{repository}/blobs/{digest}"
                done = shell.run(
                    ["curl", "-sf", "--max-time", str(BLOB_LIMIT_S), "-o", "/dev/null", url],
                    check=False,
                    timeout_s=BLOB_LIMIT_S + 5,
                )
                if done.returncode != 0:
                    raise BedError(f"{name}: no blob {digest} ({url})")

            walk(
                reference,
                _manifest_fetcher(shell, name, repository),
                blob,
                architecture=architecture,
                name=name,
            )
        # The registry may still be writing a blob when its request returns.
        wait_for(
            lambda: not absent(out, table),
            READY_TIMEOUT_S,
            interval=poll_s,
            on_timeout=lambda: (
                f"the store is not whole after {READY_TIMEOUT_S} s, lacking:\n"
                + "\n".join(absent(out, table))
            ),
        )
    except WaitTimeoutError as exc:
        raise BedError(str(exc)) from exc
    finally:
        if started:
            shell.run(["docker", "rm", "-f", WARM_CONTAINER], check=False)
    shell.run(["chown", "-R", f"{os.getuid()}:{os.getgid()}", str(out)], privileged=True)
    (out / NAMES_FILE).write_text("".join(f"{name}\n" for name in names(table)), encoding="utf-8")


def _merged_daemon_json(text: str, mirror: str) -> str:
    """Return the runner's daemon.json *text* with *mirror* as its registry mirror."""
    try:
        config = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError as exc:
        raise BedError(f"{DAEMON_JSON} is not JSON: {exc}") from exc
    config["registry-mirrors"] = [mirror]
    return json.dumps(config, indent=2) + "\n"


def container_daemon_json(table: "Mapping[str, Any]", run_dir: Path) -> Path:
    """Write and return the daemon.json every bed container mounts.

    The mirror is the runner on the NAT network's gateway address, which each container reaches
    whatever else it is attached to.
    """
    [nat] = [net for net in networks(dict(table)) if net.kind == "nat"]
    gateway = next(ipaddress.ip_network(nat.subnet).hosts())
    path = run_dir / "container-daemon.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"registry-mirrors": [f"http://{gateway}:{MIRROR_PORT}"]}, indent=2)
    path.write_text(text + "\n", encoding="utf-8")
    return path


def _no_blob(_digest: str) -> None:
    """Ask nothing of a layer: the serve check reads manifests alone."""


def _runner_daemon_json(shell: Shell) -> str:
    """Return the text of the runner's daemon.json; an absent file is an empty one.

    Raises:
        BedError: The file exists and cannot be read.
    """
    if shell.run(["test", "-e", DAEMON_JSON], check=False, privileged=True).returncode != 0:
        return ""
    return shell.run(["cat", DAEMON_JSON], privileged=True).stdout


def serve(shell: Shell, directory: Path, run_dir: Path, *, poll_s: float = 1) -> Path:
    """Serve the store of *directory* as the mirror of this runner and of the bed's containers.

    The order: verify, load the registry image, make it the runner's mirror and restart Docker,
    start the registry, and check that it serves every manifest of every name, the attestation
    included. Returns the daemon.json for the containers to mount.

    Raises:
        BedError: The directory does not verify, the runner's daemon.json cannot be read, or the
            registry does not serve a manifest.
    """
    table = hosts_table.read_hosts()
    verify(directory, table)
    shell.run(["docker", "load", "-i", str(directory / REGISTRY_TAR)])
    merged = _merged_daemon_json(_runner_daemon_json(shell), f"http://127.0.0.1:{MIRROR_PORT}")
    with tempfile.TemporaryDirectory() as staging:
        staged = Path(staging) / "daemon.json"
        staged.write_text(merged, encoding="utf-8")
        shell.run(["install", "-m", "644", str(staged), DAEMON_JSON], privileged=True)
    shell.run(["systemctl", "restart", "docker"], privileged=True)
    shell.run(
        [
            "docker",
            "run",
            "-d",
            "--pull",
            "never",
            "--name",
            REGISTRY_CONTAINER,
            "-p",
            f"{MIRROR_PORT}:5000",
            "-v",
            f"{(directory / STORE).resolve()}:/var/lib/registry:ro",
            LOCAL_REGISTRY,
        ]
    )
    _wait_for_registry(shell, poll_s)
    architecture = machine_architecture()
    for name in mirrored(table):
        repository, reference = repository_and_reference(name)
        walk(
            reference,
            _manifest_fetcher(shell, name, repository),
            _no_blob,
            architecture=architecture,
            name=name,
        )
    return container_daemon_json(table, run_dir)


_ACCESS_LINE = re.compile(
    r'"(?:GET|HEAD) /v2/(?P<repository>\S+?)/(?P<kind>manifests|blobs)/'
    r"(?P<reference>[^\s?]+)(?P<query>\?\S*)? "
    r'HTTP/[\d.]+" (?P<status>\d{3}) '
)


def check_registry_log(
    shell: Shell, table: "Mapping[str, Any] | None" = None, *, listed: "Sequence[str]" = ()
) -> None:
    """Refuse a registry that is gone, whose log shows no use of its store, or that missed.

    Only the access lines count: the status is the number after the quoted request. The store
    is meant to hold, under ``manifests`` or ``blobs`` of a repository it holds, a digest or the
    reference :func:`repository_and_reference` gives a name; a 404 for one of those is a miss.
    Any other 404 is wanted or harmless: Docker 29 looks for signatures these images do not
    have (the ``referrers`` path and the ``sha256-<hex>`` tag), and a name the store lacks goes
    to Docker Hub. A 404 shows the miss, not who served the request afterwards. :func:`serve`
    has fetched every name's manifest, so each held repository must also show a 200 for one,
    or the log is not one this function can read. Those 200s are :func:`serve`'s own, so each
    name of *listed* (the ``images`` of the hosts of the bring-up) must also show a 200 for its
    own reference with ``ns=docker.io`` in the query, which Docker's requests carry and
    ``curl``'s do not: a container asked the mirror. The guard covers the bring-up, not the
    pulls a test makes later.

    Raises:
        BedError: The registry does not answer, its log cannot be read or shows no request for
            a repository, no container asked the mirror for a listed name, or a request is named.
    """
    if not _registry_answers(shell):
        raise BedError(f"the registry {REGISTRY_CONTAINER} no longer answers")
    wanted: "dict[str, set[str]]" = {}
    for name in mirrored(table):
        repository, reference = repository_and_reference(name)
        wanted.setdefault(repository, set()).add(reference)
    log = shell.run(["docker", "logs", REGISTRY_CONTAINER], timeout_s=30)
    served: "set[str]" = set()
    asked: "set[tuple[str, str]]" = set()
    for line in f"{log.stdout}\n{log.stderr}".splitlines():
        found = _ACCESS_LINE.search(line)
        if not found or found.group("repository") not in wanted:
            continue
        repository, reference = found.group("repository"), found.group("reference")
        if found.group("status") == "200" and found.group("kind") == "manifests":
            served.add(repository)
            if "ns=docker.io" in (found.group("query") or ""):
                asked.add((repository, reference))
        elif found.group("status") == "404" and (
            reference.startswith("sha256:") or reference in wanted[repository]
        ):
            raise BedError(
                f"the registry answered 404 to a request its store holds: {line.strip()}"
            )
    for repository in sorted(wanted.keys() - served):
        raise BedError(f"the registry log shows no request for a manifest of {repository}")
    for name in sorted(set(listed)):
        if repository_and_reference(name) not in asked:
            raise BedError(f"no container asked the mirror for {name}")


def main(argv: "Sequence[str] | None" = None) -> int:
    """Run the command line; return its exit status."""
    parser = argparse.ArgumentParser(prog="base_images", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("names")
    sub.add_parser("fill").add_argument("--out", type=Path, required=True)
    sub.add_parser("verify").add_argument("--dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "names":
            print("\n".join(names()))
        elif args.command == "fill":
            fill(RealShell(), args.out)
        else:
            verify(args.dir)
    except BedError as exc:
        print(f"base_images: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
