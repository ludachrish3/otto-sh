"""The hosted bed's base images (``scripts/bed/base_images.py``) against a recorded shell.

Nothing here runs Docker: the names come from today's tree, the fill and the serve go through
the one ``Shell`` seam, and the store is a directory of the files a registry would write.
"""

import subprocess

import pytest

from scripts.bed import base_images, runner_bed
from scripts.bed.runner_bed import BedError

UBUNTU_22 = "ubuntu:22.04@sha256:f8094bc50f643efc04935a4bc01e4050c7e117cfaefc6653c8215aa876f7762f"
UBUNTU_24 = "ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09"
REGISTRY = "registry:3.1.5@sha256:b16f50434f3fc0f545c4b340b166b0d80f229c027859729bff1407396d006586"


def _done(stdout: str = "", returncode: int = 0) -> "subprocess.CompletedProcess[str]":
    return subprocess.CompletedProcess([], returncode, stdout, "")


def test_the_names_are_those_of_todays_tree_sorted_with_the_registry_and_its_digest():
    assert base_images.names() == sorted(
        ["alpine:3.20", "centos:7", "ubuntu:22.04", UBUNTU_22, UBUNTU_24, REGISTRY]
    )
    assert base_images.REGISTRY == REGISTRY


def test_a_name_is_read_from_a_host_row_and_a_dockerfile_never_restated(tmp_path, monkeypatch):
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text("FROM debian:12 AS base\n", encoding="utf-8")
    monkeypatch.setattr(base_images, "DOCKERFILES", (dockerfile,))
    table = {"host": {"a": {"images": ["busybox:1.36"]}, "b": {}}}
    assert base_images.names(table) == sorted(["busybox:1.36", "debian:12", REGISTRY])


def test_an_arg_default_is_the_base_and_a_stage_name_is_not_a_base():
    text = (
        "# a comment\n"
        "ARG BASE=ubuntu:22.04@sha256:abc\n"
        "FROM ${BASE} AS compiler\n"
        "FROM $BASE AS runtime\n"
        "FROM compiler AS later\n"
        "FROM --platform=linux/amd64 alpine:3.20\n"
        "FROM Runtime\n"
        "FROM scratch\n"
    )
    assert base_images.dockerfile_bases(text) == [
        "ubuntu:22.04@sha256:abc",
        "ubuntu:22.04@sha256:abc",
        "alpine:3.20",
    ]


def test_a_stage_named_like_an_image_is_still_not_taken_for_a_base():
    assert base_images.dockerfile_bases("FROM ubuntu:24.04 AS base\nFROM base AS host\n") == [
        "ubuntu:24.04"
    ]


def test_a_from_line_that_cannot_be_read_is_an_error_not_a_skip():
    with pytest.raises(BedError, match="cannot read"):
        base_images.dockerfile_bases("FROM\n")


def test_the_bed_dockerfile_is_one_path_for_the_build_and_the_names():
    assert base_images.DOCKERFILES[0] == base_images.ROOT / runner_bed.BED_DOCKERFILE
    assert runner_bed.BED_DOCKERFILE in runner_bed.build_command(runner_bed.TARGETS[0])


def test_an_argument_without_a_default_is_refused_by_name():
    with pytest.raises(BedError, match="BASE"):
        base_images.dockerfile_bases("ARG BASE\nFROM ${BASE}\n")


@pytest.mark.parametrize(
    ("name", "repository", "reference"),
    [
        ("alpine:3.20", "library/alpine", "3.20"),
        ("alpine", "library/alpine", "latest"),
        ("grafana/grafana:11", "grafana/grafana", "11"),
        (UBUNTU_22, "library/ubuntu", UBUNTU_22.split("@")[1]),
    ],
)
def test_a_name_is_a_repository_and_the_reference_a_pull_asks_for(name, repository, reference):
    assert base_images.repository_and_reference(name) == (repository, reference)


def test_a_name_of_another_registry_is_refused():
    with pytest.raises(BedError, match="Docker Hub"):
        base_images.repository_and_reference("ghcr.io/org/image:1")
