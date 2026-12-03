"""The small pure builders and readers a stack's staging removal is made of.

Each one is a string or a list computed from its inputs, with no parent in
sight, so each is pinned here by its exact output.
"""

from pathlib import Path

import pytest

from otto.docker.staging import (
    TrustedRefs,
    _collect_env_file_refs,
    _relative_bind_sources,
    _services_of,
    direct_names_command,
    mount_refusal,
    recreate_command,
    trusted_refs_for,
    unstage_command,
)


def test_recreate_command_removes_then_makes_the_directory():
    assert recreate_command(Path("/r/a b")) == "rm -rf '/r/a b' && mkdir -p '/r/a b'"


def test_unstage_command_mounts_the_directory_and_removes_each_name_inside_it():
    command = unstage_command(
        Path("/r/st ack/compose"), "sha256:abc", ["-rf", "data"], container="otto-unstage-k-00ff"
    )
    assert command == (
        "docker run --rm --pull never --no-healthcheck --network none --user 0:0"
        " --security-opt label=disable --name otto-unstage-k-00ff"
        " --mount 'type=bind,src=/r/st ack/compose,dst=/otto-staging,bind-recursive=disabled'"
        " --entrypoint rm sha256:abc -rf /otto-staging/-rf /otto-staging/data"
    )


def test_unstage_command_refuses_no_names():
    with pytest.raises(ValueError, match="no name"):
        unstage_command(Path("/r/a"), "sha256:abc", [], container="otto-unstage-k-00ff")


@pytest.mark.parametrize(
    ("path", "names", "fragment"),
    [
        (Path("/r/a,b"), ["x"], "','"),
        (Path('/r/a"b'), ["x"], "'\"'"),
        (Path("/r/ab"), ["x", "y\nz"], "newline"),
        (Path("/r/a\nb"), ["x"], "'\\n'"),
    ],
)
def test_mount_refusal_names_what_cannot_be_mounted_or_passed(path, names, fragment):
    why = mount_refusal(path, names)
    assert why is not None
    assert fragment in why


def test_mount_refusal_is_none_for_a_plain_path_and_names():
    assert mount_refusal(Path("/r/a b/compose"), ["data", ".hidden", "-rf"]) is None


def test_direct_names_command_lists_each_name_once_and_refuses_a_newline():
    assert direct_names_command(Path("/r/a b")) == (
        "[ -r '/r/a b' ] && [ -x '/r/a b' ] || exit 4; "
        "nl=$(printf '\\nx'); nl=${nl%x}; "
        "for f in '/r/a b'/* '/r/a b'/.[!.]* '/r/a b'/..?*; do "
        '[ -e "$f" ] || [ -L "$f" ] || continue; '
        'case "${f##*/}" in *"$nl"*) exit 3;; esac; '
        "printf '%s\\n' \"${f##*/}\"; done"
    )


_IMAGES = """\
services:
  a: {image: "alpine:3.20"}
  b: {image: "${REG}/app:1"}
  c: {build: .}
  d: just-a-string
  e: {image: 5}
  f: {image: ""}
  g: {image: "alpine:3.20"}
  h: {image: "busybox"}
"""


def test_trusted_refs_for_takes_declared_then_literal_names_in_order_once():
    trusted = trusted_refs_for(
        ["api:latest", "busybox"], [_IMAGES, "services:\n  z: {image: alpine:3.20}\n"]
    )
    assert trusted.refs == ("api:latest", "busybox", "alpine:3.20")


@pytest.mark.parametrize(
    "text", ["services: [a\n", "- a\n- b\n", "", "services:\n", "a: 2020-13-01\n"]
)
def test_trusted_refs_for_never_raises_on_an_odd_file(text):
    assert trusted_refs_for([], [text]) == TrustedRefs()


def test_trusted_refs_for_reports_an_image_holding_a_dollar():
    assert trusted_refs_for([], [_IMAGES]).skipped is True
    assert trusted_refs_for([], ["services:\n  a: {image: alpine}\n", "bad: [\n"]).skipped is False


def test_services_of_reads_the_service_mappings():
    assert _services_of("services:\n  a: {image: x}\n  b: plain\n") == [{"image": "x"}]
    assert _services_of("") == []
    assert _services_of("services: [a\n") is None
    assert _services_of("- a\n") is None


def test_an_empty_compose_file_is_accepted_by_both_readers():
    assert _collect_env_file_refs("c.yml", "") == []
    assert _relative_bind_sources("c.yml", "") == []


@pytest.mark.parametrize("reader", [_collect_env_file_refs, _relative_bind_sources])
def test_both_readers_keep_their_refusals(reader):
    with pytest.raises(ValueError, match="rendered text is not valid YAML"):
        reader("c.yml", "services: [a\n")
    with pytest.raises(ValueError, match="top level is a list, not a mapping"):
        reader("c.yml", "- a\n")
