"""What a host's declared values come to: the cases, and what is observed of each.

A host's values come from its class, its ``os_type`` profile, its lab entry,
``[host_preferences]`` and the per-call overrides. :func:`cases` holds one
input per way these meet, and :func:`observe` runs one through the pipeline and
returns every stage's result as plain JSON. ``data/resolution_golden.json``
records the results, so code that decides these values can move and be proven
to decide the same.

The cases are of two sorts. Most are written here. The rest are the host
entries of the checked-in lab files, one per distinct entry. Their inputs are
kept in the JSON too, so an edit to a lab file changes no result here:
``--write`` is what reads the lab files again.

``python -m tests.unit.host._resolution_corpus --write`` rewrites the JSON. Do
it for a change that is meant to change an outcome, and read the difference.
"""

import copy
import dataclasses
import enum
import json
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from types import SimpleNamespace
from typing import Any

from pydantic import Field, SecretStr

from otto.host import (
    Element,
    UnixHostSpec,
    create_host_from_dict,
    host_context,
    host_identity,
    options,
    register_host_class,
)
from otto.host.binary_loader import BinaryLoader
from otto.host.capability import is_default_selection
from otto.host.command_frame import CommandFrame
from otto.host.embedded_filesystem import EmbeddedFileSystem
from otto.host.os_profile import ProfileContext
from otto.host.provenance import EntryKey, entry_scope, recording
from otto.host.unix_host import UnixHost
from otto.models.base import failure_reason, is_secret_key
from otto.models.settings import OsProfileSpec
from otto.run_context import HOST_OVERRIDE_KEYS, _apply_option_overrides
from tests._fixtures.gitrepo import git_env
from tests._fixtures.lab_projection import register_fixture_host_extensions
from tests._fixtures.paths import CHECKOUT_ROOT, TESTS_ROOT

GOLDEN = TESTS_ROOT / "unit" / "host" / "data" / "resolution_golden.json"
"""``entries``, the lab files' distinct host entries, and ``outcomes``, each case's result."""

OPTION_TABLES = tuple(sorted(HOST_OVERRIDE_KEYS - {"term", "transfer"}))
"""The option tables that merge key by key."""

KINDS = ("unix", "busybox", "embedded", "zephyr", "t-corpus")
"""The ``os_type`` names the grid runs over: otto's four and a class registered here."""


@dataclass(frozen=True, kw_only=True)
class Case:
    """One input of the pipeline, and the per-call overrides applied to the host it builds."""

    id: str
    host_data: dict[str, Any]
    profiles: "dict[str, dict[str, Any]] | None" = None
    preferences: "dict[str, dict[str, Any]] | None" = None
    overrides: "dict[str, Any] | None" = None


# --- two host classes of a project --------------------------------------------


@dataclass(slots=True, kw_only=True)
class CorpusHost(UnixHost):
    """Defaults unlike its spec's: an omitted field shows which of the two the host got."""

    valid_transfers: list[str] = field(default_factory=lambda: ["ftp", "scp", "sftp"])
    docker_capable: bool = True
    release_quiet: float = 0.7


@dataclass(slots=True, kw_only=True)
class CorpusOwnHost(UnixHost):
    """Redeclares a list its spec redeclares too: the spec's own default list stands."""

    valid_terms: list[str] = field(default_factory=lambda: ["ssh"])


class CorpusOwnSpec(UnixHostSpec):
    """A spec with a default list and a ``to_host`` of its own."""

    valid_terms: list[str] = Field(default_factory=lambda: ["telnet", "ssh"])

    def to_host(self, *, ready):
        return ready.cls(**self.build_kwargs(ready))


def register_extensions() -> None:
    """Register the two classes above and what the lab files' own projects register."""
    register_fixture_host_extensions()
    register_host_class("t-corpus", CorpusHost, spec=UnixHostSpec)
    register_host_class("t-corpus-own", CorpusOwnHost, spec=CorpusOwnSpec)


# --- the written cases --------------------------------------------------------

_LOGIN = {"login": "user", "password": "secret"}
_BASE = {"ip": "192.0.2.1", "creds": [_LOGIN]}
_CONSOLE = {"server": "server", "port": 4001}

_MENUS = {"valid_terms": ["telnet", "ssh"], "valid_transfers": ["sftp", "scp"]}
_PINS = {"term": "ssh", "transfer": "scp"}
_PROFILE_MENUS = {
    "valid_terms": ["ssh", "telnet"],
    "valid_transfers": ["ftp", "scp", "sftp"],
    "term": "telnet",
    "transfer": "sftp",
}
_EMBEDDED_MENUS = {"valid_terms": ["console", "telnet"], "valid_transfers": ["console", "tftp"]}
_EMBEDDED_PINS = {"term": "telnet", "transfer": "tftp"}
_EMBEDDED_PROFILE_MENUS = {
    "valid_terms": ["telnet", "console"],
    "valid_transfers": ["tftp", "console"],
    "term": "console",
    "transfer": "console",
}

# In each table the profile and the entry share one key and have one each of their own.
_PROFILE_TABLES: dict[str, dict[str, Any]] = {
    "ssh_options": {"port": 1022, "keepalive_count_max": 3},
    "telnet_options": {"port": 1023, "rows": 50},
    "sftp_options": {"max_concurrent_transfers": 1, "send_env": ["LANG"]},
    "scp_options": {"max_concurrent_transfers": 1, "preserve": True},
    "ftp_options": {"port": 1021, "socket_timeout": 5.0},
    "nc_options": {"port": 9100, "listener_timeout": 5.0},
    "userland_options": {"elevation": "su", "stat_size": "wc"},
    "reboot_options": {"timeout": 300.0, "down_timeout": 30.0},
}
_ENTRY_TABLES: dict[str, dict[str, Any]] = {
    "ssh_options": {"port": 2022, "agent_forwarding": True},
    "telnet_options": {"port": 2023, "cols": 80},
    "sftp_options": {"max_concurrent_transfers": 2, "env": {"TZ": "UTC"}},
    "scp_options": {"max_concurrent_transfers": 2, "block_size": 4096},
    "ftp_options": {"port": 2021, "path_timeout": 7.0},
    "nc_options": {"port": 9200, "exec_name": "ncat"},
    "userland_options": {"elevation": "sudo", "checksum": "absent"},
    "reboot_options": {"timeout": 200.0, "poll_interval": 1.0},
}
_OPTION_PREFERENCES: dict[str, dict[str, Any]] = {
    ".*": {"ssh_options": {"port": 3022, "connect_timeout": 3.0}, "telnet_options": {"port": 1}},
    "dut": {"telnet_options": {"port": 3023, "connect_timeout": 3.0}},
    "another-host": {"ssh_options": {"port": 2}},
}


def _grid(kind: str) -> list[Case]:
    """One case per layer of each axis for *kind*, and the crossings where two axes meet.

    Menus, option tables and preferences are merged apart from each other but
    for two crossings: a pin against a list of a higher layer, and a table of
    the entry against a preference for the same table.
    """
    embedded = kind in ("embedded", "zephyr")
    menus, pins, profile_menus = (
        (_EMBEDDED_MENUS, _EMBEDDED_PINS, _EMBEDDED_PROFILE_MENUS)
        if embedded
        else (_MENUS, _PINS, _PROFILE_MENUS)
    )
    tables = ("reboot_options", "telnet_options") if embedded else OPTION_TABLES
    base: dict[str, Any] = {**_BASE, "os_type": kind}
    if embedded:
        base["console_options"] = _CONSOLE
    if kind == "embedded":
        base["command_frame"] = "zephyr"
    term = {".*": {"term": ["no-such-term", menus["valid_terms"][0]]}}
    both = {**_OPTION_PREFERENCES, ".*": {**_OPTION_PREFERENCES[".*"], **term[".*"]}}
    entry_tables = base | {name: _ENTRY_TABLES[name] for name in tables}
    layered, profiles = entry_tables, None
    found = []
    # busybox is itself a profile, over unix: no second profile lies under its entry.
    if kind != "busybox":
        site = {"site": {"base": kind, **profile_menus}}
        on_site = base | {"os_type": "site"}
        found += [
            Case(id="profile-pins", host_data=on_site, profiles=site),
            Case(id="lists-over-profile-pins", host_data=on_site | menus, profiles=site),
        ]
        profiles = {"site": {"base": kind} | {name: _PROFILE_TABLES[name] for name in tables}}
        layered = entry_tables | {"os_type": "site"}
    found += [
        Case(id="bare", host_data=base),
        Case(id="lists", host_data=base | menus),
        Case(id="lists-and-pins", host_data=base | menus | pins),
        Case(id="term-preferred", host_data=base | menus | pins, preferences=term),
        Case(id="tables", host_data=layered, profiles=profiles),
        Case(
            id="tables-options-preferred",
            host_data=layered,
            profiles=profiles,
            preferences=_OPTION_PREFERENCES,
        ),
        Case(
            id="tables-both-preferred",
            host_data=layered | menus | pins,
            profiles=profiles,
            preferences=both,
        ),
    ]
    return [dataclasses.replace(case, id=f"{kind}:{case.id}") for case in found]


def _override_cases() -> list[Case]:
    """One case per per-call override, and what a family or a console makes of one."""
    unix = {
        **_BASE,
        "os_type": "unix",
        "valid_terms": ["ssh", "telnet", "console"],
        "valid_transfers": ["nc", "scp", "sftp"],
        "console_options": _CONSOLE,
        **_ENTRY_TABLES,
    }
    given: dict[str, Any] = {
        "term": "telnet",
        "transfer": "sftp",
        "ssh_options": options.SshOptions(connect_timeout=4.0),
        "telnet_options": options.TelnetOptions(connect_timeout=4.0),
        "sftp_options": options.SftpOptions(send_env=["TERM"]),
        "scp_options": options.ScpOptions(preserve=True),
        "ftp_options": options.FtpOptions(socket_timeout=4.0),
        "nc_options": options.NcOptions(listener_timeout=4.0),
        "userland_options": options.UserlandOptions(stat_size="wc"),
        "reboot_options": options.RebootOptions(down_timeout=40.0),
    }
    zephyr = {**_BASE, "os_type": "zephyr"}
    return [
        Case(id="override:none", host_data=unix),
        *(Case(id=f"override:{k}", host_data=unix, overrides={k: v}) for k, v in given.items()),
        Case(
            id="override:console-drops-inherited-nc",
            host_data=unix,
            overrides={"term": "console"},
        ),
        Case(
            id="override:embedded-telnet_options",
            host_data=zephyr,
            overrides={"telnet_options": given["telnet_options"]},
        ),
        Case(
            id="override:embedded-has-no-ssh_options",
            host_data=zephyr,
            overrides={"ssh_options": given["ssh_options"]},
        ),
    ]


def _single_cases() -> list[Case]:
    """The rules that are not a layer of an axis: consoles, nulls, whole tables, refusals."""
    unix = {**_BASE, "os_type": "unix"}
    site = {**_BASE, "os_type": "site"}
    console = unix | {"valid_terms": ["console"], "console_options": _CONSOLE}
    other_login = {"login": "profile-user", "password": "secret"}
    return [
        Case(id="console:nc-pinned", host_data=console | {"transfer": "nc"}),
        Case(
            id="console:falls-back-from-nc",
            host_data=console | {"valid_transfers": ["nc", "shell"]},
        ),
        Case(
            id="console:inherited-transfer",
            host_data=console,
            preferences={".*": {"transfer": ["nc", "sftp"]}},
        ),
        Case(
            id="console:prompt-of-the-entry",
            host_data=console
            | {"console_options": _CONSOLE | {"login_prompt": "board login: ", "cols": 80}},
        ),
        Case(
            id="console:table-replaced-whole",
            host_data=site | {"console_options": _CONSOLE},
            profiles={"site": {"base": "unix", "console_options": {"server": "other", "rows": 9}}},
        ),
        Case(
            id="embedded:one-client-is-forced",
            host_data={
                **_BASE,
                "os_type": "zephyr",
                "telnet_options": {"single_client_console": False, "login": True},
            },
        ),
        Case(
            id="menu:unrelated-profile-pin-stays",
            host_data=site | {"valid_terms": ["ssh"]},
            profiles={"site": {"base": "unix", "term": "telnet", "transfer": "sftp"}},
        ),
        Case(
            id="null:pin-over-profile-pin",
            host_data=site | {"term": None},
            profiles={"site": {"base": "unix", "term": "telnet"}},
        ),
        Case(
            id="null:table-over-profile-table",
            host_data=site | {"ssh_options": None, "ftp_options": None},
            profiles={"site": {"base": "unix", "ssh_options": {"port": 1022}}},
        ),
        Case(
            id="plain:entry-over-profile",
            host_data=site
            | {
                "has_bash": True,
                "release_quiet": 0.3,
                "snmp": {"port": 1161},
                "metadata": {"a": 1},
            },
            profiles={
                "site": {
                    "base": "unix",
                    "has_bash": False,
                    "release_quiet": 0.2,
                    "board": "b1",
                    "slot": 3,
                    "snmp": {"version": "1"},
                    "metadata": {"b": 2},
                    "log": "quiet",
                }
            },
        ),
        Case(
            id="plain:profile-alone",
            host_data={"ip": "192.0.2.1", "os_type": "site"},
            profiles={"site": {"base": "zephyr", "release_quiet": 0.2, "creds": [other_login]}},
        ),
        Case(
            id="plain:creds-replaced-whole",
            host_data=site,
            profiles={"site": {"base": "unix", "creds": [other_login]}},
        ),
        Case(
            id="plain:same-value-in-both",
            host_data=site | {"release_quiet": 0.3, "ssh_options": {"port": 2222}},
            profiles={
                "site": {"base": "unix", "release_quiet": 0.3, "ssh_options": {"port": 2222}}
            },
        ),
        Case(id="plain:empty-table", host_data=unix | {"ssh_options": {}}),
        # The worked templating example's settings: a one-entry list and an id selector.
        Case(
            id="preference:by-id",
            host_data=site,
            profiles={"site": {"base": "unix", "valid_terms": ["ssh"]}},
            preferences={"du.": {"ssh_options": {"connect_timeout": 5.0}}},
        ),
        Case(id="class:docker-ranked", host_data=_ranked("t-corpus")),
        Case(
            id="class:yields-to-false",
            host_data={**_BASE, "os_type": "t-corpus", "docker_capable": False},
        ),
        Case(
            id="class:list-yields-to-profile",
            host_data=site,
            profiles={"site": {"base": "t-corpus", "valid_transfers": ["scp"]}},
        ),
        Case(id="class:list-of-the-spec", host_data={**_BASE, "os_type": "t-corpus-own"}),
        Case(
            id="class:list-of-the-spec-overridden",
            host_data={**_BASE, "os_type": "t-corpus-own", "valid_terms": ["ssh"]},
        ),
        Case(id="refused:docker-ranked", host_data=_ranked("unix")),
        Case(
            id="refused:netem-on-embedded",
            host_data={**_BASE, "os_type": "zephyr", "netem_capable": True},
        ),
        Case(id="refused:pin-outside-list", host_data=unix | _MENUS | {"transfer": "ftp"}),
        Case(id="refused:unresolved-reference", host_data={"inventory": "key", "os_type": "unix"}),
    ]


def _ranked(kind: str) -> dict[str, Any]:
    """A host ranked as a docker parent: refused unless its class or entry is docker-capable."""
    return {**_BASE, "os_type": kind, "docker_priority": 5}


def cases() -> tuple[Case, ...]:
    """Every case, sorted by id; the lab files' entries as the JSON keeps them."""
    return _cases(json.loads(GOLDEN.read_text())["entries"])


def _cases(entries: dict[str, dict[str, Any]]) -> tuple[Case, ...]:
    found = [case for kind in KINDS for case in _grid(kind)]
    found += _override_cases()
    found += _single_cases()
    found += [Case(id=name, host_data=_BASE | entry) for name, entry in entries.items()]
    return tuple(sorted(found, key=lambda case: case.id))


# --- the lab files' entries ---------------------------------------------------

_CARRIED = frozenset(
    [
        "ip",
        "creds",
        "hop",
        "interfaces",
        "name",
        "board",
        "slot",
        "site",
        "rack",
        "shelf",
        "resources",
        "metadata",
        "snmp",
        "toolchain",
        "is_virtual",
        "os_name",
        "os_version",
        "hw_version",
        "sw_version",
    ]
)
"""The entry fields that are only carried to the host, all in one way.

Left out of a lab file's entry, so no address, login, password or path of a lab
is recorded and two entries that differ in nothing else are one case."""

_NEED_INVENTORY = frozenset({"tech1-inventory", "getting-started-inventory", "routers"})
"""The trees whose lab takes its hosts from an inventory, which is joined before this pipeline."""


def _tracked_labs(root: Path) -> list[Path]:
    """The lab files git tracks under *root*, so one that only lies there never joins."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", "*lab.json", "*lab.jsonnet"],
        cwd=root,
        env=git_env(root),
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    found = [root / name for name in listed.split("\0") if name]
    return sorted(path for path in found if path.name in ("lab.json", "lab.jsonnet"))


def _lab_entries() -> dict[str, dict[str, Any]]:
    """The distinct host entries of the checked-in lab files, by file and element."""
    from scripts._lab_document import read_cell_document

    roots = {
        "tests": TESTS_ROOT / "_fixtures" / "lab_data",
        "docs": CHECKOUT_ROOT / "docs" / "examples",
    }
    found: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    for root_name, root in roots.items():
        for path in _tracked_labs(root):
            where = path.parent.relative_to(root)
            if _NEED_INVENTORY.intersection(where.parts):
                continue
            for element in read_cell_document(path)["elements"]:
                for index, host in enumerate(element["hosts"]):
                    entry = {
                        k: v for k, v in host.items() if k not in _CARRIED and not k.startswith("_")
                    }
                    if "console_options" in entry:
                        entry["console_options"] = {**entry["console_options"], "server": "server"}
                    # A table counts by the keys it states, every other field by its value.
                    shape = {k: sorted(v) if isinstance(v, dict) else v for k, v in entry.items()}
                    key = json.dumps(shape, sort_keys=True)
                    if key not in seen:
                        seen.add(key)
                        name = f"lab:{root_name}/{where.as_posix()}:{element['name']}:{index}"
                        found[name] = entry
    return found


# --- what is observed ---------------------------------------------------------


def canonical(value: object) -> object:
    """*value* as JSON that is the same on every machine, Python version and run.

    A dataclass shows the fields that differ from its defaults, so a new
    option changes no case. A secret field shows that it is set, never its
    value. A selection nobody made says so: a copy of the host may choose
    again in its place. A type this does not know is refused, so that how it
    is recorded is decided here.
    """
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, str):
        return f"{value} (default)" if is_default_selection(value) else str(value)
    if isinstance(value, PurePath):
        return value.as_posix()
    if isinstance(value, SecretStr):
        return "<redacted>"
    if isinstance(value, (CommandFrame, EmbeddedFileSystem, BinaryLoader)):
        return type(value).__name__
    if isinstance(value, Mapping):
        return {
            str(k): "<redacted>" if is_secret_key(k) else canonical(v)
            for k, v in sorted(value.items())
        }
    if isinstance(value, (list, tuple)):
        return [canonical(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(canonical(v) for v in value)
    if dataclasses.is_dataclass(value):
        return canonical({f.name: v for f, v in _fields(value) if v != _default(f)})
    raise TypeError(f"canonical: no rule for {type(value).__name__}")


def _fields(value: Any) -> "list[tuple[dataclasses.Field[Any], Any]]":
    return [(f, getattr(value, f.name)) for f in dataclasses.fields(value)]


def _default(f: "dataclasses.Field[Any]") -> object:
    return f.default if f.default_factory is dataclasses.MISSING else f.default_factory()


def _changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """What *after* says otherwise than *before*; ``None`` for a key it no longer has."""
    return {k: after.get(k) for k in before.keys() | after.keys() if before.get(k) != after.get(k)}


def _stated(spec: Any) -> Any:
    """The fields *spec* was given and their values; an unset one is the spec's own default."""
    return canonical(spec.model_dump(mode="json", exclude_unset=True))


def _host(host: Any) -> dict[str, Any]:
    """What *host* settled on, and the options its connections were really built with."""
    names = ("term", "transfer", "impairer", "valid_terms", "valid_transfers", "valid_impairers")
    shown = {name: canonical(getattr(host, name)) for name in names if hasattr(host, name)}
    options_of = {name: canonical(getattr(host, name, None)) for name in OPTION_TABLES}
    connections = host._connections
    return {
        "id": host.id,
        **shown,
        **{name: table for name, table in options_of.items() if table},
        "release_quiet": host.release_quiet,
        "connection": {
            "term": connections.term,
            "telnet_options": canonical(connections._telnet_options),
            "console_options": canonical(connections._console_options),
        },
    }


def observe(case: Case) -> dict[str, Any]:
    """Every stage's result for *case*, or the refusal a stage raised.

    The pipeline runs by itself for the specs and the constructor arguments,
    and once more in :func:`~otto.host.create_host_from_dict`, recorded, for
    the host and each value's winning layer. A case with per-call overrides
    shows only what they changed on its host; ``override:none`` is that host.
    """
    try:
        return _observed(case)
    except ValueError as refused:
        return {"error": [type(refused).__name__, failure_reason(refused)]}


def _observed(case: Case) -> dict[str, Any]:
    tables = {k: OsProfileSpec.model_validate(v) for k, v in (case.profiles or {}).items()}
    known: dict[str, Any] = {
        "element": Element(name="dut"),
        "profiles": ProfileContext.from_projects(
            projects=[SimpleNamespace(name="corpus", os_profiles=tables)]
        ),
    }
    key = EntryKey(source="corpus", origin=Path("lab.json"), element="dut", index=0)
    with recording() as trace, entry_scope(key):
        host = create_host_from_dict(
            copy.deepcopy(case.host_data), preferences=case.preferences, **known
        )
    if case.overrides:
        return {
            "override": _changes(
                _host(host), _host(_apply_option_overrides(host, **case.overrides))
            )
        }
    hc = host_context(copy.deepcopy(case.host_data), preferences=case.preferences, **known)
    lab_entry = hc.context.lab_entry
    assert lab_entry is not None
    declared = _stated(lab_entry.spec)
    ready = hc.spec.validate_in(hc.context)
    kwargs = hc.spec.build_kwargs(ready)
    for supplied in ("element", "lab_entry"):  # the context's own, the same in every case
        kwargs.pop(supplied)
    return {
        "declared": declared,
        "preferred": _changes(declared, _stated(hc.spec)),
        "selections": canonical(ready.selections),
        "kwargs": canonical(kwargs),
        "host": _host(host),
        "docker_capable": host_identity(copy.deepcopy(case.host_data), **known).docker_capable,
        "winners": [
            f"{w.field}: {w.layer.value}" + (f" ({w.detail})" if w.detail else "")
            for w in trace.entries[0].winners
        ],
    }


def _write() -> None:
    register_extensions()
    entries = _lab_entries()
    outcomes = {case.id: observe(case) for case in _cases(entries)}
    golden = {"entries": entries, "outcomes": outcomes}
    GOLDEN.write_text(json.dumps(golden, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    if sys.argv[1:] != ["--write"]:
        sys.exit(
            f"usage: python -m tests.unit.host._resolution_corpus --write  (rewrites {GOLDEN})"
        )
    _write()
