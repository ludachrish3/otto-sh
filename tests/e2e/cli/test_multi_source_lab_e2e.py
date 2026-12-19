"""Two [[lab.sources]] through the real binary: override wins, warning shows, completion unions."""

import json
from pathlib import Path

import pytest

from otto.subcache import BUILD_TIMEOUT_ENV_VAR
from tests._fixtures.labdata import lab_json_v2, write_lab_json
from tests._fixtures.project_scaffold import make_project
from tests._fixtures.recorded_tab import settle
from tests.e2e._otto_subprocess import run_otto

pytestmark = pytest.mark.hostless

SETTINGS = """\
[[lab.sources]]
name = "global"
backend = "json"
paths = ["{global_file}"]

[[lab.sources]]
name = "virtual"
backend = "json"
paths = ["lab"]
"""


def _host(element: str, ip: str) -> dict:
    return {
        "ip": ip,
        "element": element,
        "creds": [{"login": "u", "password": "p"}],
        "resources": [element],
        "labs": ["site"],
    }


def _make_project(root: Path, tmp_path: Path, *, local_hosts: list[dict]) -> Path:
    global_file = write_lab_json(tmp_path / "global-hosts.json", [_host("alt1", "10.0.0.1")])
    return make_project(
        root,
        name="multisrc",
        extra=SETTINGS.format(global_file=global_file),
        # Only the global source DECLARES `site` (spec §2.1); the project-local
        # file contributes members only. Two declarations would be a second,
        # independent override — the labs-entry one (spec §6, §9) — and it
        # warns in the same words whether or not any element collides. That
        # would make the control below unsatisfiable and would let the
        # override test pass on a warning it is not about.
        files={"lab/lab.json": json.dumps(lab_json_v2(local_hosts, declare_labs=False))},
    )


def test_list_hosts_unions_sources_and_surfaces_the_override(tmp_path: Path) -> None:
    project = _make_project(
        tmp_path / "multisrc",
        tmp_path,
        local_hosts=[_host("alt1", "10.9.9.9"), _host("test2", "10.0.0.2")],
    )
    xdir = tmp_path / "xdir"
    xdir.mkdir()

    result = run_otto(["lab", "show", "--depth", "1"], xdir=xdir, roots=project, lab="site")
    combined = result.stdout + result.stderr

    assert result.returncode == 0, combined
    # Union: the project-only host appears beside the overridden global one.
    assert "alt1" in combined  # global record, overridden locally
    assert "test2" in combined  # project-local only
    # Transparency (spec §3): the override warning reaches the user, naming
    # both source labels. If this is red because the warning is emitted
    # before logging reaches the console, FIX THE EMISSION PATH — do not
    # weaken this assertion; the warning is the override's safety story.
    assert "overrides" in combined
    assert "multisrc/virtual" in combined  # the winning source
    assert "multisrc/global" in combined  # the source it shadowed


def test_show_lab_renders_the_winning_record_not_the_shadowed_one(tmp_path: Path) -> None:
    """The override's DIRECTION, through the CLI (spec §6.1): the LATER source wins.

    The sibling above proves both sources are live and that the override is
    announced naming both labels — but every one of its assertions holds just
    as well if the merge kept the WRONG record: "overrides" still prints, and
    both host ids are still listed either way. Only a rendered field can tell
    the two directions apart.

    ``otto lab show`` is the cheapest CLI surface that shows one:
    ``--depth 1`` prints host ids and kinds and nothing else. Its default
    depth (all) already reaches each host's address, so no extra flag
    is needed. The losing ip must be ABSENT, not merely out-ranked — an
    override replaces the record wholesale rather than blending fields.
    """
    project = _make_project(
        tmp_path / "multisrc",
        tmp_path,
        local_hosts=[_host("alt1", "10.9.9.9"), _host("test2", "10.0.0.2")],
    )
    xdir = tmp_path / "xdir"
    xdir.mkdir()

    result = run_otto(["lab", "show"], xdir=xdir, roots=project, lab="site")
    combined = result.stdout + result.stderr

    assert result.returncode == 0, combined
    assert "10.9.9.9" in combined, combined  # project-local record took effect
    assert "10.0.0.1" not in combined, combined  # the global record it shadowed is gone


def test_list_hosts_without_a_collision_says_nothing_about_overrides(tmp_path: Path) -> None:
    """Positive control: same two sources, no colliding host id, no override talk.

    Same project shape, same flags, same banner — only the collision is removed
    (the local source drops its ``alt1`` record). Anything the sibling test
    matches on must therefore come from the override itself and not from
    startup noise that a two-source project prints regardless.

    Not "identical records in both sources": a colliding id warns per spec
    §6.1 whether or not the two records agree, and the composite deliberately
    does not compare them (an override that changes nothing is still an
    override taking effect). Removing the collision is the control that keeps
    the product rule intact.
    """
    project = _make_project(
        tmp_path / "multisrc", tmp_path, local_hosts=[_host("test2", "10.0.0.2")]
    )
    xdir = tmp_path / "xdir"
    xdir.mkdir()

    result = run_otto(["lab", "show", "--depth", "1"], xdir=xdir, roots=project, lab="site")
    combined = result.stdout + result.stderr

    assert result.returncode == 0, combined
    assert "alt1" in combined  # global source
    assert "test2" in combined  # project-local source
    assert "overrides" not in combined


def test_host_completion_offers_the_union_without_warning_into_the_shell(tmp_path: Path) -> None:
    """`otto -l site host <TAB>` offers both sources' hosts, silently (spec §6.3).

    Completion reads ``list_host_summaries``, not ``load_lab``: the union is
    the same, but the override warning must NOT appear — a warning printed
    into a completing shell corrupts the candidate list the shell is parsing.
    """
    project = _make_project(
        tmp_path / "multisrc",
        tmp_path,
        local_hosts=[_host("alt1", "10.9.9.9"), _host("test2", "10.0.0.2")],
    )
    xdir = tmp_path / "xdir"
    xdir.mkdir()

    result = run_otto(
        [],
        xdir=xdir,
        roots=project,
        extra_env={
            "_OTTO_COMPLETE": "complete_bash",
            "COMP_WORDS": "otto -l site host ",
            "COMP_CWORD": "4",
            BUILD_TIMEOUT_ENV_VAR: "60",  # a loaded machine must not turn the first TAB partial
        },
    )
    settle({"OTTOPATH": str(project), "OTTO_HOME": str(xdir / "otto-home")})

    assert result.returncode == 0, result.stdout + result.stderr
    names = {line.split(",", 1)[-1] for line in result.stdout.splitlines() if line}
    assert {"alt1", "test2"} <= names, names
    assert "overrides" not in result.stdout + result.stderr
