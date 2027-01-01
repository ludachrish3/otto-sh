"""The hosted bed's base images against a registry that is a fake shell: fill, verify and serve.

Nothing here runs Docker. ``FakeRegistry`` answers ``curl`` as a pull-through registry would, from
a small index of two platforms with an attestation each, and writes the store as a registry writes
it, so what verify reads is what a fill made.
"""

import hashlib
import json
import subprocess
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from scripts.bed import base_images, common, runner_bed
from scripts.bed.runner_bed import BedError
from tests.unit.scripts import test_runner_bed as bed_tests
from tests.unit.scripts.test_runner_bed import Recorder

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

REGISTRY = "registry:3.1.5@sha256:b16f50434f3fc0f545c4b340b166b0d80f229c027859729bff1407396d006586"


def _done(stdout: str = "", returncode: int = 0) -> "subprocess.CompletedProcess[str]":
    return subprocess.CompletedProcess([], returncode, stdout, "")


# --- a small registry: an index of two platforms with an attestation each -------------------


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _doc(document: "dict") -> bytes:
    return json.dumps(document, sort_keys=True).encode()


@dataclass
class Tree:
    """One name's objects as an upstream registry holds them, by digest, with what a pull wants."""

    top: bytes
    objects: "dict[str, bytes]"
    manifests: "set[str]"
    wanted: "set[str]"
    unwanted: "set[str]"
    attestation: str = ""
    layer: str = ""

    @property
    def digest(self) -> str:
        return _digest(self.top)


def _tree(seed: str) -> Tree:
    objects: "dict[str, bytes]" = {}
    manifests: "set[str]" = set()
    parts: "dict[str, set[str]]" = {}
    layers: "dict[str, str]" = {}
    heads: "dict[str, str]" = {}

    def add(data: bytes) -> str:
        objects[_digest(data)] = data
        return _digest(data)

    def manifest(kind: str, arch: str) -> str:
        config = add(f"config {seed} {kind} {arch}".encode())
        layer = add(f"layer {seed} {kind} {arch}".encode())
        digest = add(
            _doc({
                "schemaVersion": 2,
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "config": {"digest": config, "size": 1},
                "layers": [{"digest": layer, "size": 1}],
            })
        )  # fmt: skip
        manifests.add(digest)
        parts[f"{kind}-{arch}"] = {digest, config, layer}
        layers[f"{kind}-{arch}"] = layer
        return digest

    children = []
    for arch in ("amd64", "arm64"):
        image = manifest("image", arch)
        attestation = manifest("attestation", arch)
        heads[arch] = attestation
        children.append({"digest": image, "platform": {"os": "linux", "architecture": arch}})
        children.append({
            "digest": attestation,
            "platform": {"os": "unknown", "architecture": "unknown"},
            "annotations": {"vnd.docker.reference.digest": image},
        })  # fmt: skip
    top = _doc({
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.index.v1+json",
        "manifests": children,
    })  # fmt: skip
    return Tree(
        top,
        objects,
        manifests,
        wanted=parts["image-amd64"] | parts["attestation-amd64"],
        unwanted=parts["image-arm64"] | parts["attestation-arm64"],
        attestation=heads["amd64"],
        layer=layers["image-amd64"],
    )


@dataclass
class FakeRegistry(Recorder):
    """A shell whose ``curl`` is a pull-through registry: it answers from *trees* and keeps a store.

    A manifest or blob asked for is written under *store* as the registry would write it, so
    what verify reads is what a fill made. *fail_on* is a digest whose request answers 22.
    """

    trees: "dict[str, Tree]" = field(default_factory=dict)
    store: "Path | None" = None
    fail_on: str = ""
    asked: "list[str]" = field(default_factory=list)

    def run(self, argv, *, check=True, privileged=False, timeout_s=None):
        command = list(argv)
        url = command[-1]
        if command[:3] == ["docker", "save", "-o"]:
            Path(command[3]).write_bytes(b"an image archive")
        if command[0] != "curl" or ("/manifests/" not in url and "/blobs/" not in url):
            return super().run(argv, check=check, privileged=privileged, timeout_s=timeout_s)
        self.calls.append(command)
        self.limits.append(timeout_s)
        repository, kind, reference = url.split("/v2/")[1].rsplit("/", 2)
        self.asked.append(reference)
        tree = self.trees[repository]
        if self.fail_on and self.fail_on == reference:
            return _done("", 22)
        if reference in tree.objects:
            body = tree.objects[reference]
        elif (
            reference.startswith("sha256:") and reference == tree.digest
        ) or not reference.startswith("sha256:"):
            body = tree.top
        else:
            return _done("", 22)
        if self.store is not None:
            self._keep(repository, kind, reference, body)
        return _done(body.decode() if kind == "manifests" else "")

    def _keep(self, repository: str, kind: str, reference: str, body: bytes) -> None:
        assert self.store is not None
        digest = reference if reference.startswith("sha256:") else _digest(body)
        value = digest.split(":")[1]
        root = self.store / "docker/registry/v2"
        data = root / "blobs/sha256" / value[:2] / value / "data"
        data.parent.mkdir(parents=True, exist_ok=True)
        data.write_bytes(body)
        home = root / "repositories" / repository
        links = [
            home / ("_manifests/revisions" if kind == "manifests" else "_layers") / "sha256" / value
        ]
        if kind == "manifests" and not reference.startswith("sha256:"):
            links.append(home / "_manifests/tags" / reference / "current")
        for link in links:
            (link / "link").parent.mkdir(parents=True, exist_ok=True)
            (link / "link").write_text(digest, encoding="utf-8")


ALPINE_TABLE = {"host": {"a": {"images": ["alpine:3.20"]}}}


@pytest.fixture(autouse=True)
def _one_name_on_this_platform(monkeypatch):
    """The names of the tests below are the table's own, on an amd64 machine."""
    monkeypatch.setattr(base_images, "DOCKERFILES", ())
    monkeypatch.setattr(base_images, "machine_architecture", lambda: "amd64")
    monkeypatch.setattr(runner_bed.hosts_table, "read_hosts", lambda *a, **k: _bed_table())


def _bed_table() -> "dict":
    real = deepcopy(_REAL_TABLE)
    for key, row in real["host"].items():
        row["images"] = ["alpine:3.20"] if key == "test1" else []
    return real


_REAL_TABLE = runner_bed.hosts_table.read_hosts()


def _fresh_registry(out: Path) -> FakeRegistry:
    return FakeRegistry(trees={"library/alpine": _tree("alpine")}, store=out / "store")


def _filled(tmp_path: Path) -> "tuple[Path, FakeRegistry]":
    out = tmp_path / "images"
    registry = _fresh_registry(out)
    base_images.fill(registry, out, poll_s=0.01)
    return out, registry


def test_the_fill_asks_for_this_platforms_image_and_its_attestation_and_nothing_else(tmp_path):
    out, registry = _filled(tmp_path)
    tree = registry.trees["library/alpine"]
    asked = set(registry.asked)
    assert tree.wanted <= asked
    assert not tree.unwanted & asked
    assert "3.20" in asked
    base_images.verify(out)


def test_the_fill_pulls_the_registry_image_with_docker_and_the_names_with_curl_only(tmp_path):
    out, registry = _filled(tmp_path)
    lines = registry.lines()
    assert lines[:3] == [
        f"docker pull -q {REGISTRY}",
        f"docker tag {REGISTRY} bed-registry",
        f"docker save -o {out}/registry.tar bed-registry",
    ]
    assert [line for line in lines if line.startswith("docker pull")] == [lines[0]]
    run = next(line for line in lines if line.startswith("docker run -d"))
    assert "--name otto-bed-warm" in run
    assert "REGISTRY_PROXY_REMOTEURL=https://registry-1.docker.io" in run
    assert f"{out}/store:/var/lib/registry" in run
    assert lines[-2:] == [
        "docker rm -f otto-bed-warm",
        f"chown -R {registry.privileged[0][2]} {out}",
    ]
    assert (out / "images.txt").read_text().split() == base_images.names(ALPINE_TABLE | {})


def test_every_curl_has_a_time_limit_and_the_shell_one_beyond_it(tmp_path):
    _, registry = _filled(tmp_path)
    curls = [
        (c, lim) for c, lim in zip(registry.calls, registry.limits, strict=True) if c[0] == "curl"
    ]
    assert curls
    for command, limit in curls:
        assert "--max-time" in command, command
        assert limit is not None
        assert limit > int(command[command.index("--max-time") + 1])


def test_the_list_is_written_last_and_a_cut_off_fill_has_none(tmp_path):
    out = tmp_path / "images"
    registry = _fresh_registry(out)
    tree = registry.trees["library/alpine"]
    registry.fail_on = max(tree.wanted & tree.manifests)
    with pytest.raises(BedError):
        base_images.fill(registry, out, poll_s=0.01)
    assert not (out / "images.txt").exists()


def test_a_failed_request_stops_the_fill_naming_the_image_and_the_digest(tmp_path):
    out = tmp_path / "images"
    registry = _fresh_registry(out)
    tree = registry.trees["library/alpine"]
    victim = min(tree.wanted - tree.manifests)
    registry.fail_on = victim
    with pytest.raises(BedError) as raised:
        base_images.fill(registry, out, poll_s=0.01)
    assert "alpine:3.20" in str(raised.value)
    assert victim in str(raised.value)
    assert registry.lines()[-1] == "docker rm -f otto-bed-warm"
    assert registry.asked.count(victim) == 1, "no retry"


def test_an_index_without_this_platforms_image_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(base_images, "machine_architecture", lambda: "s390x")
    out = tmp_path / "images"
    with pytest.raises(BedError, match="linux/s390x"):
        base_images.fill(_fresh_registry(out), out, poll_s=0.01)


def test_this_machines_platform_is_amd64_or_arm64_and_nothing_else(monkeypatch):
    monkeypatch.undo()
    for machine, arch in (("x86_64", "amd64"), ("aarch64", "arm64"), ("arm64", "arm64")):
        monkeypatch.setattr(common.platform, "machine", lambda m=machine: m)
        assert base_images.machine_architecture() == arch
    monkeypatch.setattr(common.platform, "machine", lambda: "riscv64")
    with pytest.raises(BedError, match="riscv64"):
        base_images.machine_architecture()


def test_the_fill_refuses_a_directory_that_is_not_empty(tmp_path):
    out = tmp_path / "images"
    out.mkdir()
    (out / "old").write_text("x")
    registry = _fresh_registry(out)
    with pytest.raises(BedError, match="not empty"):
        base_images.fill(registry, out, poll_s=0.01)
    assert registry.calls == []


def test_the_warm_registry_is_removed_only_when_the_fill_started_it(tmp_path):
    out = tmp_path / "images"
    registry = _fresh_registry(out)
    registry.rules.append((lambda c: c[:3] == ["docker", "run", "-d"], _done("", 125)))
    with pytest.raises(BedError):
        base_images.fill(registry, out, poll_s=0.01)
    assert "docker rm -f otto-bed-warm" not in registry.lines()


def test_a_registry_that_never_answers_ends_the_fill(tmp_path, monkeypatch):
    monkeypatch.setattr(base_images, "READY_TIMEOUT_S", 0.05)
    out = tmp_path / "images"
    registry = _fresh_registry(out)
    registry.rules.append((lambda c: c[-1].endswith("/v2/"), _done("", 7)))
    with pytest.raises(BedError, match="did not answer"):
        base_images.fill(registry, out, poll_s=0.01)
    assert registry.asked == []


def test_the_fill_waits_until_the_store_is_whole_before_it_stops_the_registry(
    tmp_path, monkeypatch
):
    answers = [["a blob"], ["a blob"], []]
    monkeypatch.setattr(base_images, "absent", lambda *a, **k: answers.pop(0))
    out = tmp_path / "images"
    registry = _fresh_registry(out)
    base_images.fill(registry, out, poll_s=0.01)
    assert answers == []
    assert (out / "images.txt").is_file()


def test_a_store_that_never_becomes_whole_ends_the_fill_naming_what_lacks(tmp_path, monkeypatch):
    monkeypatch.setattr(base_images, "READY_TIMEOUT_S", 0.05)
    monkeypatch.setattr(base_images, "absent", lambda *a, **k: ["alpine:3.20: sha256:aa (missing)"])
    out = tmp_path / "images"
    registry = _fresh_registry(out)
    with pytest.raises(BedError, match="sha256:aa"):
        base_images.fill(registry, out, poll_s=0.01)
    assert not (out / "images.txt").exists()
    assert "docker rm -f otto-bed-warm" in registry.lines()


# --- verify, over a real small tree ---------------------------------------------------------


def _file(directory: Path, digest: str) -> Path:
    value = digest.split(":")[1]
    return directory / "store/docker/registry/v2/blobs/sha256" / value[:2] / value / "data"


def test_a_store_has_its_blobs_where_a_registry_writes_them(tmp_path):
    out, registry = _filled(tmp_path)
    digest = registry.trees["library/alpine"].digest
    value = digest.split(":")[1]
    assert (out / f"store/docker/registry/v2/blobs/sha256/{value[:2]}/{value}/data").is_file()
    assert (
        out
        / "store/docker/registry/v2/repositories/library/alpine/_manifests/tags/3.20/current/link"
    ).read_text() == digest


def test_a_whole_directory_verifies_and_names_none_missing(tmp_path):
    out, _ = _filled(tmp_path)
    assert base_images.absent(out) == []
    base_images.verify(out)


def test_a_directory_without_its_list_is_a_fill_that_was_cut_off(tmp_path):
    out, _ = _filled(tmp_path)
    (out / "images.txt").unlink()
    with pytest.raises(BedError, match="did not finish"):
        base_images.verify(out)


def test_a_list_that_is_not_this_checkouts_names_is_refused(tmp_path):
    out, _ = _filled(tmp_path)
    (out / "images.txt").write_text("alpine:3.20\n", encoding="utf-8")
    with pytest.raises(BedError, match="does not list"):
        base_images.verify(out)


def test_a_directory_without_the_registry_image_is_refused(tmp_path):
    out, _ = _filled(tmp_path)
    (out / "registry.tar").unlink()
    with pytest.raises(BedError, match=r"registry\.tar"):
        base_images.verify(out)


def test_a_missing_attestation_is_named(tmp_path):
    out, registry = _filled(tmp_path)
    attestation = registry.trees["library/alpine"].attestation
    _file(out, attestation).unlink()
    with pytest.raises(BedError) as raised:
        base_images.verify(out)
    assert f"alpine:3.20: {attestation} (missing)" in str(raised.value)


def test_a_missing_layer_is_named(tmp_path):
    out, registry = _filled(tmp_path)
    tree = registry.trees["library/alpine"]
    layer = tree.layer
    _file(out, layer).unlink()
    assert base_images.absent(out) == [f"alpine:3.20: {layer} (missing)"]


def test_a_blob_that_does_not_hash_to_its_digest_is_corrupt(tmp_path):
    out, registry = _filled(tmp_path)
    tree = registry.trees["library/alpine"]
    layer = tree.layer
    _file(out, layer).write_bytes(b"flipped")
    assert base_images.absent(out) == [f"alpine:3.20: {layer} (corrupt)"]


def test_a_corrupt_manifest_is_named(tmp_path):
    out, registry = _filled(tmp_path)
    digest = registry.trees["library/alpine"].digest
    _file(out, digest).write_bytes(b"{}")
    assert base_images.absent(out) == [f"alpine:3.20: {digest} (corrupt)"]


def test_a_digest_the_repository_does_not_link_is_named(tmp_path):
    out, registry = _filled(tmp_path)
    tree = registry.trees["library/alpine"]
    layer = tree.layer
    home = out / "store/docker/registry/v2/repositories/library/alpine"
    (home / "_layers/sha256" / layer.split(":")[1] / "link").unlink()
    [line] = base_images.absent(out)
    assert layer in line
    assert "not linked" in line


def test_an_empty_link_and_a_link_to_another_blob_are_named(tmp_path):
    out, registry = _filled(tmp_path)
    tree = registry.trees["library/alpine"]
    home = out / "store/docker/registry/v2/repositories/library/alpine"
    (home / "_layers/sha256" / tree.layer.split(":")[1] / "link").write_text("")
    (home / "_manifests/revisions/sha256" / tree.attestation.split(":")[1] / "link").write_text(
        tree.layer
    )
    found = base_images.absent(out)
    assert len(found) == 2
    assert any(tree.layer in line and "not linked" in line for line in found)
    assert any(tree.attestation in line and "not linked" in line for line in found)


def test_a_link_with_the_right_digest_and_a_newline_is_named_for_a_layer_and_a_tag(tmp_path):
    out, registry = _filled(tmp_path)
    tree = registry.trees["library/alpine"]
    home = out / "store/docker/registry/v2/repositories/library/alpine"
    layer_link = home / "_layers/sha256" / tree.layer.split(":")[1] / "link"
    layer_link.write_text(tree.layer + "\n")
    found = base_images.absent(out)
    assert len(found) == 1
    assert tree.layer in found[0]
    layer_link.write_text(tree.layer)
    (home / "_manifests/tags/3.20/current/link").write_text(tree.digest + "\n")
    assert base_images.absent(out) == ["alpine:3.20: the tag 3.20 is not linked"]


def test_a_document_that_is_neither_an_index_nor_an_image_manifest_is_refused_naming_it():
    with pytest.raises(BedError, match=r"alpine:3\.20.*sha256:aa.*neither"):
        base_images.walk(
            "sha256:aa", lambda ref: (ref, {"schemaVersion": 2}), lambda d: None,
            architecture="amd64", name="alpine:3.20",
        )  # fmt: skip


def test_an_image_manifest_with_no_layers_is_allowed():
    seen = []
    document = {"config": {"digest": "sha256:c"}, "layers": []}
    base_images.walk(
        "3.20", lambda ref: (ref, document), seen.append, architecture="amd64", name="x"
    )
    assert seen == ["sha256:c"]


def test_a_manifest_asked_for_by_digest_must_hash_to_it(tmp_path):
    tree = _tree("alpine")
    registry = FakeRegistry(trees={"library/alpine": tree})
    wrong = "sha256:" + "0" * 64
    registry.trees["library/alpine"].objects[wrong] = tree.top
    fetch = base_images._manifest_fetcher(registry, "alpine:3.20", "library/alpine")
    with pytest.raises(BedError, match="hashes to"):
        fetch(wrong)
    assert fetch(tree.digest)[0] == tree.digest


def test_a_tag_that_is_not_linked_is_named(tmp_path):
    out, _ = _filled(tmp_path)
    (
        out
        / "store/docker/registry/v2/repositories/library/alpine/_manifests/tags/3.20/current/link"
    ).unlink()
    assert base_images.absent(out) == ["alpine:3.20: the tag 3.20 is not linked"]


def test_the_names_command_prints_them_one_a_line(capsys):
    assert base_images.main(["names"]) == 0
    assert capsys.readouterr().out.splitlines() == base_images.names()


def test_the_verify_command_exits_one_naming_what_is_missing(tmp_path, capsys):
    assert base_images.main(["verify", "--dir", str(tmp_path)]) == 1
    assert "images.txt" in capsys.readouterr().err


# --- serve ----------------------------------------------------------------------------------


def _serving(tmp_path: Path, **kwargs) -> "tuple[Path, FakeRegistry]":
    out, filled = _filled(tmp_path)
    return out, FakeRegistry(trees=filled.trees, **kwargs)


def test_serve_verifies_loads_sets_the_mirror_restarts_docker_then_starts_the_registry_and_checks(
    tmp_path,
):
    out, rec = _serving(tmp_path)
    base_images.serve(rec, out, tmp_path / "run", poll_s=0.01)
    lines = rec.lines()
    order = [
        next(i for i, line in enumerate(lines) if line.startswith(prefix))
        for prefix in (
            "docker load -i",
            "test -e /etc/docker/daemon.json",
            "install -m 644",
            "systemctl restart docker",
            "docker run -d --pull never --name otto-bed-registry",
            "curl -sf --max-time 5 -o /dev/null http://127.0.0.1:5000/v2/",
            "curl -sf --max-time 30 -H",
        )
    ]
    assert order == sorted(order)
    assert len(set(order)) == len(order)
    run = next(line for line in lines if line.startswith("docker run -d"))
    assert "-p 5000:5000" in run
    assert f"{out}/store:/var/lib/registry:ro" in run
    assert run.endswith(" bed-registry")
    assert ["systemctl", "restart", "docker"] in rec.privileged


def test_serve_checks_every_manifest_of_this_platform_the_attestation_included(tmp_path):
    out, rec = _serving(tmp_path)
    base_images.serve(rec, out, tmp_path / "run", poll_s=0.01)
    tree = rec.trees["library/alpine"]
    assert set(rec.asked) == {"3.20"} | (tree.wanted & tree.manifests)
    assert not tree.unwanted & set(rec.asked)


def test_serve_ends_naming_a_manifest_the_registry_does_not_serve(tmp_path):
    out, rec = _serving(tmp_path)
    tree = rec.trees["library/alpine"]
    rec.fail_on = min(tree.wanted & tree.manifests)
    with pytest.raises(BedError) as raised:
        base_images.serve(rec, out, tmp_path / "run", poll_s=0.01)
    assert "alpine:3.20" in str(raised.value)
    assert rec.fail_on in str(raised.value)


def test_serve_keeps_the_other_keys_of_the_runners_daemon_json(tmp_path):
    out, rec = _serving(tmp_path)
    existing = json.dumps({"log-driver": "local", "registry-mirrors": ["https://old"]})
    rec.rules.append((lambda c: c[:2] == ["cat", "/etc/docker/daemon.json"], _done(existing)))
    base_images.serve(rec, out, tmp_path / "run", poll_s=0.01)
    install = next(c for c in rec.privileged if c[0] == "install")
    assert install[-1] == "/etc/docker/daemon.json"
    assert install[:3] == ["install", "-m", "644"]
    assert not Path(install[3]).is_relative_to(tmp_path), "staged in a temporary directory"


def test_serve_writes_the_merged_daemon_json(tmp_path, monkeypatch):
    out, rec = _serving(tmp_path)
    existing = json.dumps({"log-driver": "local", "registry-mirrors": ["https://old"]})
    rec.rules.append((lambda c: c[:2] == ["cat", "/etc/docker/daemon.json"], _done(existing)))
    seen = {}
    real_run = rec.run

    def run(argv, **kw):
        if argv[0] == "install":
            seen["text"] = Path(argv[3]).read_text()
        return real_run(argv, **kw)

    monkeypatch.setattr(rec, "run", run)
    base_images.serve(rec, out, tmp_path / "run", poll_s=0.01)
    assert json.loads(seen["text"]) == {
        "log-driver": "local",
        "registry-mirrors": ["http://127.0.0.1:5000"],
    }


def test_serve_makes_a_daemon_json_when_the_runner_has_none(tmp_path, monkeypatch):
    out, rec = _serving(tmp_path)
    rec.rules.append((lambda c: c[:2] == ["test", "-e"], _done("", 1)))
    seen = {}
    real_run = rec.run

    def run(argv, **kw):
        if argv[0] == "install":
            seen["text"] = Path(argv[3]).read_text()
        return real_run(argv, **kw)

    monkeypatch.setattr(rec, "run", run)
    base_images.serve(rec, out, tmp_path / "run", poll_s=0.01)
    assert json.loads(seen["text"]) == {"registry-mirrors": ["http://127.0.0.1:5000"]}
    assert not [c for c in rec.calls if c[0] == "cat"]


def test_serve_refuses_a_daemon_json_it_cannot_read_before_it_changes_anything(tmp_path):
    out, rec = _serving(tmp_path)
    rec.rules.append((lambda c: c[0] == "cat", _done("", 1)))
    with pytest.raises(BedError):
        base_images.serve(rec, out, tmp_path / "run", poll_s=0.01)
    assert not [c for c in rec.calls if c[0] in ("install", "systemctl")]


def test_serve_refuses_a_daemon_json_that_is_not_json_before_it_changes_anything(tmp_path):
    out, rec = _serving(tmp_path)
    rec.rules.append((lambda c: c[0] == "cat", _done("{not json")))
    with pytest.raises(BedError, match="not JSON"):
        base_images.serve(rec, out, tmp_path / "run", poll_s=0.01)
    assert not [c for c in rec.calls if c[0] in ("install", "systemctl")]


def test_the_containers_mirror_is_the_runner_on_the_nat_networks_gateway(tmp_path):
    out, rec = _serving(tmp_path)
    path = base_images.serve(rec, out, tmp_path / "run", poll_s=0.01)
    assert json.loads(path.read_text()) == {"registry-mirrors": ["http://10.0.2.1:5000"]}


def test_a_directory_that_does_not_verify_changes_nothing_on_the_runner(tmp_path):
    out, filled = _filled(tmp_path)
    layer = filled.trees["library/alpine"].layer
    _file(out, layer).unlink()
    rec = Recorder()
    with pytest.raises(BedError, match=layer):
        base_images.serve(rec, out, tmp_path / "run", poll_s=0.01)
    assert rec.calls == []


# --- the registry's log ---------------------------------------------------------------------


def _access(path: str, status: int, size: int = 199, query: str = "?ns=docker.io") -> str:
    return (
        f'172.17.0.1 - - [27/Dec/2026:10:56:09 +0000] "GET {path}{query} HTTP/1.1" '
        f'{status} {size} "" "docker/29.1.3"'
    )


def _served(repository: str = "library/alpine") -> str:
    """The access line of a manifest the registry served: what every readable log holds."""
    return _access(f"/v2/{repository}/manifests/3.20", 200, query="")


def _asked(name: str) -> str:
    """The access line of a container's Docker asking the mirror for *name*."""
    repository, reference = base_images.repository_and_reference(name)
    return _access(f"/v2/{repository}/manifests/{reference}", 200, 0)


def _logged(*lines: str, status: int = 0) -> Recorder:
    return Recorder(
        [(lambda c: c[:2] == ["docker", "logs"], _done("\n".join(lines) + "\n", status))]
    )


def test_a_404_access_line_for_a_repository_the_store_holds_is_refused_naming_the_request():
    line = _access("/v2/library/alpine/manifests/sha256:6243dec9", 404)
    with pytest.raises(BedError) as raised:
        base_images.check_registry_log(_logged(line))
    assert "/v2/library/alpine/manifests/sha256:6243dec9" in str(raised.value)


def test_a_404_for_a_repository_the_store_lacks_is_wanted_and_a_200_is_fine():
    base_images.check_registry_log(
        _logged(_served(), _access("/v2/library/busybox/manifests/1.36", 404))
    )


def test_only_the_status_field_counts_not_a_404_elsewhere_on_the_line():
    byte_count = _access("/v2/library/alpine/blobs/sha256:a404b", 200, size=404)
    structured = (
        "time=x msg=response http.request.uri=/v2/library/alpine/manifests/3.20 "
        "http.response.status=404 http.response.duration=404ms"
    )
    base_images.check_registry_log(_logged(_served(), byte_count, structured))


def test_the_optional_signature_lookups_of_docker_29_are_not_a_miss():
    hexed = "6243dec9286873e0392f0527f96c394684dc6fa12661f0bd19253dcd5561e70a"
    base_images.check_registry_log(
        _logged(
            _served(),
            _access(f"/v2/library/alpine/referrers/sha256:{hexed}", 404),
            _access(f"/v2/library/alpine/manifests/sha256-{hexed}", 404),
        )
    )


def test_a_404_for_a_tag_the_names_list_is_refused_and_one_for_another_tag_is_not():
    with pytest.raises(BedError, match=r"manifests/3\.20"):
        base_images.check_registry_log(_logged(_access("/v2/library/alpine/manifests/3.20", 404)))
    base_images.check_registry_log(
        _logged(_served(), _access("/v2/library/alpine/manifests/3.19", 404))
    )


def test_a_container_must_have_asked_the_mirror_for_each_listed_name():
    listed = ["alpine:3.20", "centos:7"]
    table = _bed_table()
    table["host"]["test1"]["images"] = listed
    own = _served() + "\n" + _served("library/centos")
    with pytest.raises(BedError, match=r"no container asked the mirror for alpine:3\.20"):
        base_images.check_registry_log(_logged(own), table, listed=listed)
    with pytest.raises(BedError, match=r"no container asked the mirror for centos:7"):
        base_images.check_registry_log(_logged(own, _asked("alpine:3.20")), table, listed=listed)
    base_images.check_registry_log(
        _logged(own, _asked("alpine:3.20"), _asked("centos:7")), table, listed=listed
    )


def test_a_log_that_shows_no_served_manifest_does_not_pass():
    structured = "http.request.uri=/v2/library/alpine/manifests/3.20 http.response.status=200"
    for log in ("", structured, _access("/v2/library/alpine/blobs/sha256:aa", 200)):
        with pytest.raises(BedError, match="shows no request"):
            base_images.check_registry_log(_logged(log))


def test_a_bare_name_wants_latest_and_a_name_with_a_digest_does_not_want_its_tag(monkeypatch):
    table = _bed_table()
    table["host"]["test1"]["images"] = ["alpine", f"busybox:1.36@sha256:{'a' * 64}"]
    served = _served() + "\n" + _served("library/busybox")
    for repository, tag in (("alpine", "latest"), ("busybox", "1.36")):
        line = _access(f"/v2/library/{repository}/manifests/{tag}", 404)
        if repository == "alpine":
            with pytest.raises(BedError, match="latest"):
                base_images.check_registry_log(_logged(served, line), table)
        else:
            base_images.check_registry_log(_logged(served, line), table)


def test_a_registry_log_that_cannot_be_read_is_an_error_not_a_pass():
    held = {base_images.repository_and_reference(name)[0] for name in base_images.mirrored()}
    lines = [_served(repository) for repository in sorted(held)]
    base_images.check_registry_log(_logged(*lines))
    with pytest.raises(BedError):
        base_images.check_registry_log(_logged(*lines, status=1))


def test_a_registry_that_no_longer_answers_is_an_error_before_its_log_is_read():
    rec = _logged()
    rec.rules.insert(0, (lambda c: c[0] == "curl", _done("", 7)))
    with pytest.raises(BedError, match="no longer answers"):
        base_images.check_registry_log(rec)
    assert not [c for c in rec.calls if c[0] == "docker"]


# --- through runner_bed up ------------------------------------------------------------------


def _up(tmp_path, monkeypatch, log: str = "", **kw) -> Recorder:
    log = log or "\n".join((_served(), _asked("alpine:3.20")))
    monkeypatch.setattr(runner_bed, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(runner_bed, "BED_FILE", tmp_path / "run" / "bed.json")
    monkeypatch.setattr(runner_bed, "UNITS_FILE", tmp_path / "run" / "units.json")
    monkeypatch.delenv("BED_LABS", raising=False)
    out, filled = _filled(tmp_path)
    rec = bed_tests._happy()
    served = FakeRegistry(trees=filled.trees)
    original = rec.run

    def run(argv, **options):
        if argv[0] == "curl" or argv[:2] == ["docker", "logs"]:
            if argv[0] == "curl":
                rec.calls.append(list(argv))
                return served.run(argv, **options)
            rec.calls.append(list(argv))
            return _done(log)
        return original(argv, **options)

    monkeypatch.setattr(rec, "run", run)
    runner_bed.up(rec, images=out, timeout_s=5, poll_s=0.01, **kw)
    return rec


def test_up_serves_the_images_and_checks_them_before_anything_is_built(tmp_path, monkeypatch):
    rec = _up(tmp_path, monkeypatch)
    lines = rec.lines()
    first_build = next(i for i, line in enumerate(lines) if line.startswith("docker build"))
    last_check = max(i for i, line in enumerate(lines) if "/manifests/" in line)
    restart = lines.index("systemctl restart docker")
    start = next(i for i, line in enumerate(lines) if "--name otto-bed-registry" in line)
    assert restart < start < last_check < first_build
    mount = f"{tmp_path}/run/container-daemon.json:/etc/docker/daemon.json:ro"
    containers = [c for c in bed_tests._runs(rec) if "--privileged" in c]
    assert len(containers) == 3
    assert all(mount in " ".join(c) for c in containers)


def test_up_reads_the_registry_log_once_roles_and_guests_are_ready(tmp_path, monkeypatch):
    rec = _up(tmp_path, monkeypatch)
    lines = rec.lines()
    logs = lines.index("docker logs otto-bed-registry")
    assert logs > max(i for i, line in enumerate(lines) if "systemctl show" in line)
    assert logs < next(i for i, line in enumerate(lines) if "scripts/lab_health.py" in line)


def test_up_fails_on_a_404_for_a_repository_the_store_holds(tmp_path, monkeypatch):
    line = _access("/v2/library/alpine/manifests/sha256:6243", 404)
    with pytest.raises(BedError, match="sha256:6243"):
        _up(tmp_path, monkeypatch, log=line)


def test_up_fails_when_no_container_asked_the_mirror_for_a_listed_image(tmp_path, monkeypatch):
    with pytest.raises(BedError, match=r"no container asked the mirror for alpine:3\.20"):
        _up(tmp_path, monkeypatch, log=_served())


def test_up_fails_when_the_registry_has_exited(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_bed, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(runner_bed, "BED_FILE", tmp_path / "run" / "bed.json")
    monkeypatch.setattr(runner_bed, "UNITS_FILE", tmp_path / "run" / "units.json")
    monkeypatch.delenv("BED_LABS", raising=False)
    out, filled = _filled(tmp_path)
    rec = bed_tests._happy()
    served = FakeRegistry(trees=filled.trees)
    original = rec.run
    state = {"ready": False}

    def run(argv, **options):
        if argv[0] == "curl":
            rec.calls.append(list(argv))
            if argv[-1].endswith("/v2/") and state["ready"]:
                return _done("", 7)
            return served.run(argv, **options)
        if "systemctl" in argv and "ActiveState" in " ".join(argv):
            state["ready"] = True
        return original(argv, **options)

    monkeypatch.setattr(rec, "run", run)
    with pytest.raises(BedError, match="no longer answers"):
        runner_bed.up(rec, images=out, timeout_s=5, poll_s=0.01)


def test_up_without_images_serves_nothing_and_mounts_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_bed, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(runner_bed, "BED_FILE", tmp_path / "run" / "bed.json")
    monkeypatch.setattr(runner_bed, "UNITS_FILE", tmp_path / "run" / "units.json")
    monkeypatch.delenv("BED_LABS", raising=False)
    rec = bed_tests._happy()
    runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    text = "\n".join(rec.lines())
    assert "otto-bed-registry" not in text
    assert "daemon.json" not in text
    assert "restart docker" not in text


def test_the_registry_log_is_kept_by_the_diagnostics(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_bed, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(runner_bed, "BED_FILE", tmp_path / "run" / "bed.json")
    monkeypatch.setattr(runner_bed, "UNITS_FILE", tmp_path / "run" / "units.json")
    monkeypatch.delenv("BED_LABS", raising=False)
    rec = Recorder()
    runner_bed.diagnostics(rec, tmp_path / "diag")
    assert "docker logs otto-bed-registry" in rec.lines()
    assert (tmp_path / "diag" / "runner" / "registry-log.txt").is_file()


def test_a_name_by_digest_is_walked_from_that_digest_and_verifies(tmp_path, monkeypatch):
    tree = _tree("alpine")
    table = _bed_table()
    table["host"]["test1"]["images"] = [f"alpine@{tree.digest}"]
    monkeypatch.setattr(runner_bed.hosts_table, "read_hosts", lambda *a, **k: table)
    out = tmp_path / "images"
    registry = FakeRegistry(trees={"library/alpine": tree}, store=out / "store")
    base_images.fill(registry, out, poll_s=0.01)
    assert registry.asked[0] == tree.digest
    base_images.verify(out)
