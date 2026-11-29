"""``entry``'s cache write stores what the cache's sections collect.

``otto.cli.main.entry`` is the one writer: it rebuilds the cache on root
``--help`` through ``write_completion_cache``, which stores what each section
in ``otto.config.cache_sections`` collects (``Section.collect``). Every
section takes the CLI's walkers, its root app and its dispatch key from
``otto.cli.main._completion_collectors``.

This test hands ``entry`` collectors that are all marked: walkers that return
marked values, a toy root app, and a dispatch key that app answers to only
when it is the one handed in. It lets ``entry`` write the cache in a child
process (the way a user's ``otto --help`` does) and requires the stored
``names`` and ``shim`` payloads to equal what the sections collect from the
same collectors, per section key. A writer that bypasses the collectors, or
passes the real app, key or scope seams, stores something else and fails here. So does one
that passes its own project list: of the two projects, the second's required
dependency is missing, so the dependency-ordered list (``bootstrap()``'s
``ordered_projects``) leaves it out while discovery, the list the sections read,
keeps it.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from otto.config.env import is_otto_env_var
from tests._fixtures.generated_project import generate_project
from tests._fixtures.project_scaffold import make_project

PROBE = """
import json, sys

import typer
from typer.core import TyperGroup

import otto.cli.main as main
from otto.config.cache_sections import CliCollectors

real = main._completion_collectors
KEY = "zz-parity-key"


# Lists one child, and resolves it only under the marked dispatch key.
class KeyedGroup(TyperGroup):
    def list_commands(self, ctx):
        return ["zz-parity-app"]

    def get_command(self, ctx, name):
        if ctx.meta.get(KEY) == [name] == ["zz-parity-app"]:
            return TyperGroup(name=name)
        return None


toy = typer.Typer(cls=KeyedGroup)


@toy.callback()
def root():
    pass


def marked(projects):
    cli = real(projects)
    return CliCollectors(
        instructions=lambda scope: [*cli.instructions(scope), {"name": "zz-parity-instruction"}],
        commands=lambda scope: [*cli.commands(scope), {"name": "zz-parity-command"}],
        app=toy,
        pending_key=KEY,
        option_candidates=cli.option_candidates,
        leaf_candidates=cli.leaf_candidates,
        node_admission=cli.node_admission,
        node_scoped=lambda path, callback: path != ("zz-parity-app",),
        builtin_markers=cli.builtin_markers,
    )


main._completion_collectors = marked
sys.argv = ["otto", "--help"]
try:
    main.entry()
except SystemExit:
    pass

from otto.config.project import discover
from otto.config.cache_sections import section_by_name

projects = discover().projects
cli = marked(projects)
print(json.dumps({
    "names": section_by_name("names").collect(projects, cli),
    "shim": section_by_name("shim").collect(projects, cli),
}, sort_keys=True))
"""


SKIPPED = "zz-parity-skipped"


@pytest.fixture
def project_env(tmp_path):
    project = generate_project(tmp_path, files=4, dirs=1)
    skipped = make_project(
        tmp_path / "skipped",
        name=SKIPPED,
        extra='[dependencies]\nrequired = ["zz-parity-missing"]\n',
    )
    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env["OTTOPATH"] = os.pathsep.join([str(project), str(skipped)])
    env["OTTO_HOME"] = str(tmp_path / "home")
    return env


def test_entry_stores_what_the_sections_collect(project_env):
    p = subprocess.run(
        [sys.executable, "-c", PROBE],
        env=project_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert p.returncode == 0, p.stderr
    collected = json.loads(p.stdout.strip().splitlines()[-1])
    caches = list(Path(project_env["OTTO_HOME"]).rglob("completion_cache.json"))
    assert len(caches) == 1, caches
    stored = json.loads(caches[0].read_text())["sections"]
    names, shim = stored["names"]["payload"], stored["shim"]["payload"]
    assert {"name": "zz-parity-instruction"} in names["instructions"]
    assert "test_options" not in names
    assert {"name": "zz-parity-command"} in names["commands"]
    assert set(names["option_candidates"]) == {"rows", "uses"}
    assert list(shim["tree"]["commands"]) == ["zz-parity-app"]  # the toy app, under its key
    assert shim["tree"]["commands"]["zz-parity-app"]["scoped"] is False  # the handed-in seam
    assert len(names["project_scopes"]) == 2  # the dependency-skipped project's record too
    assert len(shim["tables"]) == 2  # the dependency-skipped project too
    for section, payload in [["names", names], ["shim", shim]]:
        assert sorted(payload) == sorted(collected[section]), section
        for key in payload:
            assert payload[key] == collected[section][key], f"{section}.{key}"
