"""A project exercising every completion source the shim must reproduce (spec §6)."""

from pathlib import Path

from tests._fixtures.labdata import write_lab_json
from tests._fixtures.project_scaffold import make_project

CREDS = [{"login": "u", "password": "p"}]
DUT1_CREDS = [
    *CREDS,
    {"login": "root", "password": "r", "proxy": "su"},
    {"login": "tel", "password": "t", "protocols": ["telnet"]},
    {"login": "u", "password": "p2", "protocols": ["telnet"]},
]
"""dut1 carries the two cred shapes `--user` completion must tell apart: a proxied login
(dropped by `get`/`put`'s direct flavour) and a telnet-scoped login (dropped by --term ssh);
`u` also appears twice, once unscoped and once telnet-scoped (different password per
protocol — `cred_identity` differs by scope) — a login scoped to several protocols is
offered once."""
HOSTS = [
    {
        "ip": "10.0.0.1",
        "element": "dut1",
        "labs": ["east"],
        "creds": DUT1_CREDS,
        "docker_capable": True,
        "docker_priority": 10,
    },
    {
        "ip": "10.0.0.2",
        "element": "dut2",
        "labs": ["east", "west"],
        "creds": CREDS,
        "os_type": "shimos",
        "docker_capable": True,
    },
    {"ip": "10.0.0.3", "element": "box", "labs": ["west"], "creds": CREDS, "os_type": "zephyr"},
    {
        "ip": "10.0.0.4",
        "element": "dut3",
        "labs": ["west"],
        "creds": CREDS,
        "docker_capable": True,
        "docker_priority": 0,
    },
    {"ip": "10.0.0.5", "element": "install", "labs": ["east"], "creds": CREDS},
    {"ip": "10.0.0.6", "element": "exec", "labs": ["east"], "creds": CREDS},
]
"""The json backend derives the ids ``dut1``, ``dut2``, ``box``, ``dut3``, ``install`` and
``exec`` from the element names; the last two are unix hosts whose ids spell host verbs, so a
TAB after ``otto host install`` must read ``install`` as the id. The docker parents shape the
default-parent rule: ``east`` has two capable hosts and dut1's priority 10 wins it; ``west``'s
dut2 and dut3 tie at priority 0, so the rule leaves ``west`` without a default parent."""
LINKS = [{"endpoints": [{"host": "dut1"}, {"host": "dut2"}]}]
"""Host-only endpoints — the shape tests/unit/config/test_completion_link_ids.py:60-75 loads."""

SETTINGS = """\
libs = ["pylib"]
init = ["shimsut_init"]

[[lab.sources]]
backend = "json"
paths = ["lab"]

[[docker.images]]
name = "api"
dockerfile = "docker/Dockerfile"
context = "docker"

[[docker.composes]]
name = "core"
path = "docker/compose.yml"
services = ["api", "db"]

[[docker.use_cases]]
name = "integration"
composes = ["core"]
"""

INIT = '''
"""Registers a host class, a nested plugin group and its options, an instruction, test options."""

import enum
from pathlib import Path
from typing import Annotated, Any

import typer

import otto
from otto.cli.docker import _image_ref_completer
from otto.cli.host import _host_id_completer
from otto.cli.test import _markers_completer, _names_completer
from otto.instructions import instruction
from otto.host.os_profile import register_host_class
from otto.host.unix_host import UnixHost
from otto.result import CommandResult
from otto.utils import Exclude, cli_exposed


class MyHost(UnixHost):
    @cli_exposed(help_="Blink the status LED.")
    async def blink(self, times: int = 1) -> CommandResult:
        return await self.exec(f"blink {times}")

    # A built-in verb overridden with an option of its own: its class's
    # command is not the union menu's `exec`.
    @cli_exposed(help_="Run one command, in a flavor.")
    async def exec(
        self,
        cmd: str,
        *,
        flavor: Annotated[str, typer.Option(help="The flavor.")] = "plain",
        timeout: float = 30.0,
        sudo: bool = False,
        user: str | None = None,
        terminal: bool | None = None,
        parse: Annotated[Any, Exclude] = None,
    ) -> CommandResult:
        return await super().exec(
            cmd, timeout=timeout, sudo=sudo, user=user, terminal=terminal, parse=parse
        )


register_host_class("shimos", MyHost)


class Kind(enum.Enum):
    fast = "fast"
    full = "full"


class Mode(enum.Enum):
    fast = "fast"
    slow = "slow"


def _undeclared(incomplete: str) -> list[str]:
    """A completer that declares no completion source: a TAB runs it live."""
    return []


plug = typer.Typer(help="A plugin group.")
nest = typer.Typer(help="A nested group.")
plug.add_typer(nest, name="nest")


@nest.command("leaf")
def leaf(
    target: Annotated[Path, typer.Argument()] = Path(),
    kind: Annotated[Kind, typer.Option("--kind")] = Kind.fast,
    loud: Annotated[bool, typer.Option("--loud/--quiet")] = False,
) -> None:
    """A nested leaf."""


otto.register_cli_command("plug", plug)


@otto.options
class _PlugOpts:
    """Registered for plug only: one field per row feature, and one per completion source kind."""

    debug: Annotated[int, typer.Option("--debug", "-d", help="Debug level.")] = 0
    size: Annotated[tuple[int, int], typer.Option(help="Width and height.")] = (1, 1)
    plain: Annotated[str, typer.Option(help="Completes nothing.")] = ""
    file: Annotated[typer.FileText | None, typer.Option(help="Echoes the fragment.")] = None
    mode: Annotated[Mode, typer.Option(help="How fast.")] = Mode.fast
    source: Annotated[str, typer.Option(autocompletion=_host_id_completer)] = ""
    pick_test: Annotated[str, typer.Option(autocompletion=_names_completer)] = ""
    pick_marker: Annotated[str, typer.Option(autocompletion=_markers_completer)] = ""
    pick_image: Annotated[str, typer.Option(autocompletion=_image_ref_completer)] = ""
    undeclared: Annotated[str, typer.Option(autocompletion=_undeclared)] = ""


otto.register_options(_PlugOpts, verbs=["plug"])


@otto.options
class _PlugClash:
    """Also registered for plug, and spells ``--debug`` too: the live command refuses to build."""

    louder: Annotated[int, typer.Option("--debug")] = 0
    clash_only: Annotated[int, typer.Option()] = 0


otto.register_options(_PlugClash, verbs=["plug"])
# A class that cannot be imported: the live command refuses, a TAB leaves it out.
otto.register_options("shimsut_gone:Missing", verbs=["plug"])


@otto.options
class _Opts:
    """blink_all's own class: ``--run-<name>`` has the type and completer of plug's ``--<name>``."""

    level: Annotated[int, typer.Option("--level", help="How bright.")] = 1
    run_plain: Annotated[str, typer.Option(help="Completes nothing.")] = ""
    run_file: Annotated[typer.FileText | None, typer.Option(help="Echoes the fragment.")] = None
    run_mode: Annotated[Mode, typer.Option(help="How fast.")] = Mode.fast
    run_source: Annotated[str, typer.Option(autocompletion=_host_id_completer)] = ""
    run_pick_test: Annotated[str, typer.Option(autocompletion=_names_completer)] = ""
    run_pick_marker: Annotated[str, typer.Option(autocompletion=_markers_completer)] = ""
    run_pick_image: Annotated[str, typer.Option(autocompletion=_image_ref_completer)] = ""
    run_undeclared: Annotated[str, typer.Option(autocompletion=_undeclared)] = ""


@instruction(options=_Opts)
async def blink_all(opts: _Opts) -> None:
    """Blink every host."""


@otto.options
class _ShimTestOpts:
    depth: Annotated[int, typer.Option("--depth")] = 1


otto.register_options(_ShimTestOpts, verbs=["test"])


@otto.options
class _HostOpts:
    """Registered for every host command."""

    trace: bool = False


otto.register_options(_HostOpts, verbs=["host"])


@otto.options
class _BlinkOpts:
    """Registered for MyHost's verb only: no other class's view offers it."""

    color: Annotated[Mode, typer.Option(help="How fast.")] = Mode.fast


otto.register_options(_BlinkOpts, verbs=["host blink"])


@otto.options
class _HostExec:
    exec_only: bool = False


otto.register_options(_HostExec, verbs=["host exec"])


@otto.options
class _HostInstall:
    install_only: bool = False


otto.register_options(_HostInstall, verbs=["host install"])
'''

SUITE = '''
import pytest

pytestmark = pytest.mark.slow


class TestShim:
    """The differential fixture class."""

    @pytest.mark.smoke
    async def test_one(self, ctx) -> None:
        pass

    async def test_two(self) -> None:
        pass
'''

NESTED = "import pytest\n\n\n@pytest.mark.deep\ndef test_deep():\n    pass\n"

PYPROJECT = '[tool.pytest.ini_options]\nmarkers = ["smoke: quick", "slow: not quick"]\n'


def make_shim_project(root: Path) -> Path:
    """Create the differential project under *root* and return it."""
    project = make_project(
        root / "shimsut",
        name="shimsut",
        version="0.1.0",
        tests=["tests"],
        extra=SETTINGS,
        files={
            "pylib/shimsut_init/__init__.py": INIT,
            "tests/test_shim_suite.py": SUITE,
            "tests/sub/test_nested.py": NESTED,
            "pyproject.toml": PYPROJECT,
            "docker/Dockerfile": "FROM scratch\n",
            "docker/compose.yml": "services: {}\n",
        },
    )
    write_lab_json(project / "lab" / "lab.json", HOSTS, links=LINKS)
    return project


SCOPED_PROJECTS = {"a": "alpha.*", "b": "beta.*", "lib": "gamma.*"}
"""The scoped workspace's projects and the one ``lab_patterns`` entry each declares."""

SCOPED_HOSTS = [
    {"ip": "10.1.0.1", "element": "alpha-dut", "labs": ["alpha1"], "creds": CREDS},
    {"ip": "10.1.0.2", "element": "beta-dut", "labs": ["beta1"], "creds": CREDS},
    {"ip": "10.1.0.3", "element": "gamma-dut", "labs": ["gamma1"], "creds": CREDS},
    {"ip": "10.1.0.4", "element": "delta-dut", "labs": ["delta1"], "creds": CREDS},
]
"""One host per lab. ``delta1`` is a lab no project's patterns admit, so ``-l`` never offers it."""

_SCOPED_SETTINGS = """\
libs = ["pylib"]
init = ["{name}_init"]
{lab_sources}{project}{requires}
[[docker.images]]
name = "{name}-img"
dockerfile = "docker/Dockerfile"
context = "docker"

[[docker.composes]]
name = "{name}-core"
path = "docker/compose.yml"
services = ["{name}-api", "web"]

[[docker.use_cases]]
name = "{name}-stack"
composes = ["{name}-core"]
"""

_SCOPED_INIT = '''
"""{name}'s entries: a project-only instruction, a standalone instruction and a root verb."""

from typing import Annotated

import typer

import otto
from otto.cli.docker import _use_case_completer
from otto.instructions import instruction
from otto.project import ProjectActions, register_project_actions


class {title}Actions(ProjectActions):
    @instruction(require_dependencies=False)
    async def {name}_flash(self) -> None:
        """{name}'s project instruction."""


register_project_actions({title}Actions)


@instruction("{name}-tool")
async def {name}_tool() -> None:
    """{name}'s standalone instruction."""


def {name}_verb() -> None:
    """{name}'s root verb."""


otto.register_cli_command("{name}-verb", {name}_verb, lab_free=True, help="{name}'s verb.")

UseCase = Annotated[str, typer.Option("--use-case", autocompletion=_use_case_completer)]
'''

_B_OPT_OUTS = '''

def b_wide(use_case: UseCase = "") -> None:
    """b's verb registered scoped=False: it sees every project's use-cases."""


otto.register_cli_command("b-wide", b_wide, lab_free=True, scoped=False, accepts_options=True)

grp = typer.Typer(help="b's scoped group.")


@grp.command("open")
def b_open(use_case: UseCase = "") -> None:
    """A leaf opted out of the scope."""


b_open.__cli_scoped__ = False


@grp.command("closed")
def b_closed(use_case: UseCase = "") -> None:
    """A scoped leaf beside it."""


otto.register_cli_command("b-grp", grp, lab_free=True, accepts_options=True)
'''

_SCOPED_LEVEL = """

@otto.options
class {title}Level:
    {name}_level: Annotated[{kind}, typer.Option("--{name}-level")] = {default}


otto.register_options({title}Level, verbs=["run", "b-wide", "b-grp", "host"])
"""
"""What each scoped project's init ends with: an options class of its own, registered for
``run``, b's two opt-outs and every host command. ``a``'s takes a value; ``b``'s and ``lib``'s
are flags."""


_SCOPED_PROJECT_TABLE = '\n[project]\nlab_patterns = ["{pattern}"]\nhost_patterns = [".*"]\n'


def make_scoped_shim_workspace(root: Path, *, undeclared: "tuple[str, ...]" = ()) -> "list[Path]":
    """Create the scoped workspace's three projects under *root*; return their roots.

    A project named in *undeclared* has no ``[project]`` table: it takes part
    under every lab.

    ``a`` (``alpha.*``) requires ``lib`` (``gamma.*``); ``b`` (``beta.*``) also
    registers ``b-wide`` (``scoped=False``) and ``b-grp``, whose ``open`` leaf
    is ``__cli_scoped__ = False``; both accept registered options. Each of
    the three registers ``--<name>-level`` for ``run``, ``b-wide``, ``b-grp``
    and ``host`` (``a``'s takes a value). Each project declares an image, a compose
    (whose ``web`` service every project shares) and a use-case, and one test
    file, ``tests/test_<name>.py``, marked ``<name>mark``. ``a`` holds the labs.
    """
    roots = []
    for name, pattern in SCOPED_PROJECTS.items():
        settings = _SCOPED_SETTINGS.format(
            name=name,
            lab_sources='\n[[lab.sources]]\nbackend = "json"\npaths = ["lab"]\n'
            if name == "a"
            else "",
            project="" if name in undeclared else _SCOPED_PROJECT_TABLE.format(pattern=pattern),
            requires='\n[dependencies]\nrequired = ["lib"]\n' if name == "a" else "",
        )
        init = _SCOPED_INIT.format(name=name, title=name.capitalize())
        project = make_project(
            root / name,
            name=name,
            version="1.0.0",
            tests=["tests"],
            extra=settings,
            files={
                f"pylib/{name}_init/__init__.py": (
                    init
                    + (_B_OPT_OUTS if name == "b" else "")
                    + _SCOPED_LEVEL.format(
                        name=name,
                        title=name.capitalize(),
                        kind="int" if name == "a" else "bool",
                        default="0" if name == "a" else "False",
                    )
                ),
                f"tests/test_{name}.py": (
                    f"import pytest\n\n\n@pytest.mark.{name}mark\ndef test_in_{name}():\n    pass\n"
                ),
                "docker/Dockerfile": "FROM scratch\n",
                "docker/compose.yml": "services: {}\n",
            },
        )
        roots.append(project)
    write_lab_json(roots[0] / "lab" / "lab.json", SCOPED_HOSTS)
    return roots
