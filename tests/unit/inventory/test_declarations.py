"""Whether anything declares an inventory is answered by the readers the builder uses (#455).

``nothing_declared`` lets a command that builds no inventory skip importing
what builds one. It is only safe while it agrees with the builder, so every
case here drives BOTH over the same settings: where it says nothing is
declared the built view is empty, and where a settings file cannot be read
the two raise the same error.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from otto.host.inventory_ref import DEFAULT_INVENTORY
from otto.inventory import InventoryError, build_inventory_view
from otto.inventory.declarations import nothing_declared
from tests._fixtures.fake_project import fake_project
from tests._fixtures.paths import CHECKOUT_ROOT


def _json_table(path: Path) -> dict:
    """A json inventory table over a file holding one record."""
    path.write_text(json.dumps({"k": {"ip": "10.0.0.1"}}))
    return {"backend": "json", "path": str(path)}


def _toml_table(header: str, table: dict) -> str:
    """*table* (string values only) as TOML under *header*."""
    return header + "\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in table.items())


def _project(tmp_path: Path, **settings):
    root = tmp_path / "p"
    root.mkdir(exist_ok=True)
    return fake_project("p", root=root, settings=settings)


def _user(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "user-settings.toml"
    path.write_text(body)
    return path


# What a project file may hold and still declare nothing: the table absent, or
# empty (``inventory_declaration`` counts an empty table as absent).
_PROJECT_DECLARES_NOTHING = {
    "no-tables": {},
    "empty-inventory": {"inventory": {}},
    "empty-creds": {"creds": {}},
    "empty-inventories": {"inventories": []},
    "unrelated-tables": {"docker": {"images": []}, "libs": ["pylib"]},
}

# What a user file may hold and still declare nothing; ``None`` is no file at all.
_USER_DECLARES_NOTHING = {
    "absent": None,
    "empty": "",
    "unrelated": "[cache]\nenabled = true\n",
}


@pytest.mark.parametrize("project", _PROJECT_DECLARES_NOTHING)
@pytest.mark.parametrize("user", _USER_DECLARES_NOTHING)
def test_nothing_declared_is_an_empty_view(tmp_path, project, user):
    """The fast answer and the builder agree wherever the fast answer is taken."""
    body = _USER_DECLARES_NOTHING[user]
    user_file = tmp_path / "absent.toml" if body is None else _user(tmp_path, body)
    projects = [_project(tmp_path, **_PROJECT_DECLARES_NOTHING[project])]

    assert nothing_declared(projects=projects, user_settings_path=user_file) is True
    view = build_inventory_view(projects=projects, user_settings_path=user_file)
    assert view.names() == []
    assert view.fingerprint() == "none"


def test_no_project_and_no_user_file_declares_nothing(tmp_path):
    absent = tmp_path / "absent.toml"
    assert nothing_declared(projects=[], user_settings_path=absent) is True
    assert build_inventory_view(projects=[], user_settings_path=absent).names() == []


def _declaring_cases(tmp_path: Path) -> dict:
    """Every form a declaration takes: name -> (project settings, user file body, names)."""
    table = _json_table(tmp_path / "inv.json")
    entry = {"name": "virtual", **table}
    default_entry = {"name": DEFAULT_INVENTORY, **table}
    return {
        "project-inventory": ({"inventory": table}, None, [DEFAULT_INVENTORY]),
        "project-named": ({"inventories": [entry]}, None, ["virtual"]),
        "project-default-entry": ({"inventories": [default_entry]}, None, [DEFAULT_INVENTORY]),
        "user-inventory": ({}, _toml_table("[inventory]", table), [DEFAULT_INVENTORY]),
        "user-named": ({}, _toml_table("[[inventories]]", entry), ["virtual"]),
        "user-default-entry": (
            {},
            _toml_table("[[inventories]]", default_entry),
            [DEFAULT_INVENTORY],
        ),
    }


_DECLARING = [
    "project-inventory",
    "project-named",
    "project-default-entry",
    "user-inventory",
    "user-named",
    "user-default-entry",
]


@pytest.mark.parametrize("case", _DECLARING)
def test_each_declaration_form_is_seen(tmp_path, case):
    """No form of declaration is taken for nothing, so each still reaches the builder."""
    settings, body, names = _declaring_cases(tmp_path)[case]
    user_file = tmp_path / "absent.toml" if body is None else _user(tmp_path, body)
    projects = [_project(tmp_path, **settings)]

    assert nothing_declared(projects=projects, user_settings_path=user_file) is False
    assert build_inventory_view(projects=projects, user_settings_path=user_file).names() == names


def test_the_declaring_cases_cover_every_listed_form(tmp_path):
    """The parametrize ids and the case table cannot drift apart unnoticed."""
    assert sorted(_declaring_cases(tmp_path)) == sorted(_DECLARING)


# A declaration the builder refuses is still a declaration: the fast answer
# must send it to the builder, whose error is the fingerprint's text.
_REFUSED = {
    "project-creds-alone": ({"creds": {"backend": "json", "path": "creds.json"}}, None),
    "user-creds-alone": ({}, '[creds]\nbackend = "json"\npath = "creds.json"\n'),
    "project-unknown-backend": ({"inventory": {"backend": "no-such-backend"}}, None),
    "project-entry-without-a-name": ({"inventories": [{"backend": "json"}]}, None),
}


@pytest.mark.parametrize("case", _REFUSED)
def test_a_declaration_the_builder_refuses_is_not_nothing(tmp_path, case):
    settings, body = _REFUSED[case]
    user_file = tmp_path / "absent.toml" if body is None else _user(tmp_path, body)
    projects = [_project(tmp_path, **settings)]

    assert nothing_declared(projects=projects, user_settings_path=user_file) is False
    with pytest.raises(InventoryError):
        build_inventory_view(projects=projects, user_settings_path=user_file)


# A settings file that cannot be read at all: both raise, with the same text.
_UNREADABLE = {
    "inventory-not-a-table": ({"inventory": "json"}, None),
    "creds-not-a-table": ({"creds": ["json"]}, None),
    "inventories-not-an-array": ({"inventories": {"name": "virtual"}}, None),
    "inventories-entry-not-a-table": ({"inventories": ["virtual"]}, None),
    "user-file-does-not-parse": ({}, "[inventory\n"),
    "user-file-refused-by-its-model": ({}, 'inventory = "json"\n'),
}


def _error_of(call) -> str:
    with pytest.raises(InventoryError) as raised:
        call()
    return str(raised.value)


@pytest.mark.parametrize("case", _UNREADABLE)
def test_an_unreadable_file_raises_what_the_builder_raises(tmp_path, case):
    """The error text is hashed into the fingerprint, so it must not change with who read."""
    settings, body = _UNREADABLE[case]
    user_file = tmp_path / "absent.toml" if body is None else _user(tmp_path, body)
    projects = [_project(tmp_path, **settings)]

    fast = _error_of(lambda: nothing_declared(projects=projects, user_settings_path=user_file))
    built = _error_of(lambda: build_inventory_view(projects=projects, user_settings_path=user_file))
    assert fast == built


def test_a_project_declaration_is_answered_without_reading_the_user_file(tmp_path):
    """A declaring project goes to the builder, which reports the user file's error itself."""
    projects = [_project(tmp_path, inventory=_json_table(tmp_path / "inv.json"))]
    broken = _user(tmp_path, "[inventory\n")
    assert nothing_declared(projects=projects, user_settings_path=broken) is False


# --------------------------------------------------------------------------- #
# The point of it: the fingerprint of a project with no inventory loads no builder
# --------------------------------------------------------------------------- #

_BUILDER_MODULES = [
    "otto.inventory.config",
    "otto.inventory.creds",
    "otto.inventory.view",
    "otto.models.inventory",
    "otto.host.specs",
]

_CHILD = """\
import json, sys
from pathlib import Path
from tests._fixtures.fake_project import fake_project
from otto.config import completion_cache as cc

root, settings = Path(sys.argv[1]), json.loads(sys.argv[2])
digest = cc._inventory_fingerprint([fake_project("p", root=root, settings=settings)])
loaded = [m for m in json.loads(sys.argv[3]) if m in sys.modules]
print(json.dumps({"text": digest.text, "cacheable": digest.cacheable, "loaded": loaded}))
"""


def _fingerprint_in_a_fresh_process(tmp_path: Path, settings: dict) -> dict:
    """The inventory fingerprint of one project, and which builder modules it loaded."""
    root = tmp_path / "p"
    root.mkdir(exist_ok=True)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            _CHILD,
            str(root),
            json.dumps(settings),
            json.dumps(_BUILDER_MODULES),
        ],
        capture_output=True,
        text=True,
        cwd=CHECKOUT_ROOT,
        # The session's environment, so the child keeps the suite's bytecode
        # directory and writes none into the source tree.
        env={**os.environ, "OTTO_HOME": str(home), "HOME": str(home)},
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


def test_the_fingerprint_of_no_inventory_loads_no_builder(tmp_path):
    """The saving itself: ``none`` without the builder's import graph."""
    result = _fingerprint_in_a_fresh_process(tmp_path, {})
    assert result == {"text": "none", "cacheable": True, "loaded": []}


def test_the_fingerprint_of_a_declared_inventory_loads_the_builder(tmp_path):
    """The other half, so the test above cannot pass by never looking.

    The same child, one ``[inventory]`` table more: the builder is loaded and
    the text is the inventory's own fingerprint.
    """
    result = _fingerprint_in_a_fresh_process(
        tmp_path, {"inventory": _json_table(tmp_path / "inv.json")}
    )
    assert result["loaded"] == _BUILDER_MODULES
    assert result["text"] not in ("none", "")
    assert result["cacheable"] is True


@pytest.mark.parametrize("name", ["InventoryDeclaration", "inventory_declaration"])
def test_the_moved_declaration_names_still_import_from_the_builder_module(name):
    """``otto.inventory.config`` still answers the names it exported before the move.

    The declaration reader moved to :mod:`otto.inventory.declarations`; a
    ``from otto.inventory.config import inventory_declaration`` written
    against the earlier layout must keep working, and get the same object.
    """
    import otto.inventory.config as builder
    from otto.inventory import declarations

    assert getattr(builder, name) is getattr(declarations, name)
