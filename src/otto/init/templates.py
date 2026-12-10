"""Templates ``otto init`` scaffolds into a new project.

String constants only — the scaffolding logic is :mod:`otto.init.areas`.
``SETTINGS_TEMPLATE`` follows the sshd_config comment convention: prose
comments are ``# text`` (hash-space), commented-out TOML is ``#key = value``
(no space), and the ``#:schema`` editor directive is neither. The
template drift test under ``tests/unit/init`` relies on that convention to
uncomment and validate the whole surface against ``SettingsModel``.
"""

from typing import Any

SETTINGS_TEMPLATE = """\
#:schema ./schemas/settings.schema.json
# {name} — otto project settings. Reference:
# https://otto-sh.readthedocs.io/en/stable/configuration/settings.html
# Lines starting "#key" or "#[section]" are optional settings: remove the
# leading "#" to enable them. Your editor autocompletes every field from the
# schema line above (regenerate with `otto schema export`).

name = "{name}"
version = "{version}"

# Where otto looks for things. Relative paths resolve against the project
# root (the directory holding .otto/); "~" expands to your home directory.
tests = ["tests"]     # defines where test discovery happens
libs = ["pylib"]      # added to sys.path at startup
init = ["{init_module}"]           # modules imported at startup (register instructions)

# One host's install failure stops only that host in this project's install
# waves; the others install this project's later install_order waves. Set true
# to start none of this project's later waves on any host instead.
#halt_install_on_failure = true

{lab_sources}
# --- [dependencies] — other OTTOPATH projects this project depends on --------
# Entries are "name" or "name <op> X.Y.Z[, <op> X.Y.Z ...]"; names match other
# projects' `name` fields (case/punctuation-insensitive). Required deps must be
# present and compatible or this project fails to load; optional deps warn when
# present but incompatible.
#[dependencies]
#required = ["other-project >= 1.0"]
#optional = ["nice-to-have-project"]

# --- [project] — which labs and hosts this project targets -------------------
# Optional until this project declares a product or dev tool (below), or
# registers a product/dev-tool provider; REQUIRED after (bootstrap fails loud
# without it). Regexes are FULL matches: "bench" does not match "bench-2";
# write "bench.*" to prefix-match.
#[project]
#lab_patterns = ["example_lab"]   # labs this project applies to
#host_patterns = [".*"]           # hosts of interest within those labs

# --- Products and dev tools — attach things to hosts without a provider ------
# Declare them in .otto/products.jsonnet and .otto/dev_tools.jsonnet, each an
# ordered list of entries (plain .json where no Jsonnet binding is installed).
# Declaring either one requires the [project] table above: uncomment it too.
# A one-product .otto/products.jsonnet:
#   [
#     {{ name: 'firmware', kind: 'shell', artifact: 'build/fw.bin',
#       match: {{ 'metadata.hw_rev': 'rev2' }} }},
#   ]
# A .jsonnet list imports from .otto/lib; [declared] adds import directories.
# It can also name another file for a list, in place of the default one (a
# list has one source):  products = "config/products.jsonnet"
# See https://otto-sh.readthedocs.io/en/stable/configuration/declared-products-tools.html
#[declared]
#import_paths = ["lab_data/lib"]

# --- [logging] — the run's log files ------------------------------------------
# At the end of a command otto writes synchronous.log beside verbose.log: the
# same lines grouped by host. false leaves verbose.log only (`otto log sort
# <run>` still builds the grouped file for one run).
#[logging]
#synchronous_log = false

# --- [logging.levels] — the per-library noise floor --------------------------
# Nothing needs registering: otto configures the root logger, so every logger
# in the process is already captured. This table only says what ENTERS otto's
# sinks per logger; --log-level still decides what shows.
#[logging.levels]
#asyncssh = "DEBUG"               # un-quiet one of otto's defaults
#noisy_vendor_sdk = "ERROR"       # quiet a library of your own

# --- [host_preferences."<selector>"] — scoped term/transfer preferences ------
# The quoted selector is a regex fullmatched against host ids; ".*" = all.
# Ordered lists are intersected with each host's own menu at build time.
#[host_preferences.".*"]
#term = ["ssh", "telnet"]
#transfer = ["scp", "sftp"]
#impairer = ["tc"]
# Option tables may also sit under a selector: ssh_options, telnet_options,
# sftp_options, scp_options, ftp_options, nc_options, userland_options
# (facts about the device, not a protocol), and reboot_options (the reboot
# bounds). Their fields are not listed here — the schema autocompletes them.
# Example:
#[host_preferences.".*".ssh_options]
#port = 22

# --- [os_profiles.<name>] — named OS-profile bundles for lab.json hosts ------
# `base` is the host class the profile builds on; any input the base's spec
# accepts from lab data may follow as a default applied to every host that
# selects this profile. See
# https://otto-sh.readthedocs.io/en/stable/configuration/os-profiles.html
# Built-in os_type values need no table: "unix" (the default), "busybox" (a
# BusyBox userland: ash framing, no bash, the shell transfer first),
# "embedded", "zephyr".
#[os_profiles.my-os]
#base = "unix"
#valid_terms = ["ssh"]

# --- [reservations] — reservation gate ---------------------------------------
# Backend-specific settings live in [reservations.<backend>]. See
# https://otto-sh.readthedocs.io/en/stable/cli/reservation/index.html
#[reservations]
#backend = "none"
#url = ""

# --- [inventory] + [creds] — where a referenced host's facts come from ------
# A lab.json host that says "inventory": "<key>" gets the fields listed in
# `supplies` from the inventory record under that key, and its creds from the
# creds store under the same key. Creds layer by login: lab.json over the
# inventory record over the creds store, field by field, and lab.json's order
# is the login order. The usual home for both tables is ~/.otto/settings.toml
# (declared once per user); a table here overrides it for this project. Grow
# `supplies` as inventory.json takes over more fields.
# See https://otto-sh.readthedocs.io/en/stable/configuration/inventory.html
{inventory_tables}
# A NetBox inventory instead of the json file — the token never sits in a file:
#   backend = "netbox"
#   url = "https://netbox.example"
#   token_env = "NETBOX_TOKEN"
#   filter = {{ site = "lab-a", status = "active" }}
#   cache_ttl = "24h"
# More inventories, by name: a lab.json host reads one only by naming it,
# "inventory": {{"name": "virtual", "key": "<key>"}}. An entry's creds store is
# its own [inventories.creds] sub-table. An entry named "default" stands in
# for [inventory]; declare one or the other.
#[[inventories]]
#name = "virtual"
#backend = "json"
#path = "lab_data/virtual.json"

# --- [coverage] — coverage tiers + remote gcov collection --------------------
# Embedded build settings live in [coverage.embedded] (see the coverage docs).
#[coverage]
#hosts = "{example_host_id}"
## Each tier's `kind` decides which fields it may carry: `products` and
## `toolchain` are unit-only, `max_age` is manual-only. One tier of each kind
## below, so every field is shown where it is legal.
#[coverage.tiers.nightly]
#kind = "e2e"
#precedence = 10
#color = "#22c55e"
## A unit tier harvests .gcda from the build tree at report time, one run
## per `products` view. Name each build dir in ONE view, under the product it
## tests: a dir another product also reaches is refused at report time. A dir
## may be a glob pattern, e.g. app = ["build/app/test_*"]. Each view is named
## after a declared product (any other name is refused), so one product
## filter shows its e2e and unit evidence together.
## Each view needs its OWN build dir: .gcno sit beside the objects.
## Only the products' own sources count: build the products on this machine,
## under the project root, before `otto cov report` (it reads their notes).
#[coverage.tiers.unit]
#kind = "unit"
#precedence = 20
#[coverage.tiers.unit.products]
#app = ["build/app-tests"]
## The tool the unit captures run, optional: unset, the build's own gcov stamp
## picks the reader (gcov, gcov-<major> or llvm-cov). A bare name is looked up
## on PATH; a value with a `/` is a path, `~` expanded and a relative one
## anchored at the project root. (A host's `toolchain` is a different table.)
#[coverage.tiers.unit.toolchain]
#coverage_tool = "gcov-13"  # reads the build's .gcda counters: gcov, gcov-13, llvm-cov, ...
#[coverage.tiers.manual]
#kind = "manual"
#precedence = 30
#max_age = "180d"           # flag-only aging; never drops data
#[[coverage.exclusions.rules]]
#kind = "marker"
#name = "GCOV_EXCL"          # family: _LINE / _START / _STOP
#[[coverage.exclusions.rules]]
#kind = "preprocessor"
#macros = ["DEBUG_LOG"]
#[[coverage.exclusions.rules]]
#kind = "path"
#patterns = ["vendor/**"]
#[coverage.report]
#high = 80
#medium = 70
#[coverage.tickets]
#pattern = "[A-Z]{{2,10}}-[0-9]+"
#url = "https://example.atlassian.net/browse/{{0}}"
#[coverage.overrides]
## Manual-testing override file (defaults to .otto/coverage-overrides.toml)
#file = ".otto/coverage-overrides.toml"

# --- [docker] — image builds + compose stacks --------------------------------
#[docker]
#[[docker.images]]
#name = "{name}-test"
#dockerfile = "docker/Dockerfile"
#context = "."
#target = "test"
#[docker.images.build_args]
#PORT = 8080
#[[docker.composes]]
#path = "docker/compose.yaml"
#services = ["{name}-svc"]
## Use-case fragments: what `otto docker compose up` deploys. Provider
## competition (provides, priority) and env templating (env, pass_env):
## https://otto-sh.readthedocs.io/en/stable/cli/docker/use-cases.html
#[[docker.use_cases]]
#name = "integration"
#composes = ["compose"]

# --- [monitor] — dashboard TLS (optional); see the monitor guide -------------
# tls_key without tls_cert is rejected; tls_cert alone is fine (bundled PEM).
#[monitor]
#tls_cert = "~/.otto/tls/monitor-cert.pem"
#tls_key = "~/.otto/tls/monitor-key.pem"
"""

EXAMPLE_LAB_NAME = "example_lab"
"""The lab the scaffold declares — the one name every printed next step passes to ``--lab``."""

EXAMPLE_HOST_ID = "example-device"
"""The scaffold's example host id, the one the templates name.

No printed next step passes it to ``host``: until its address is edited it is
the TEST-NET placeholder ``192.0.2.1``, and the quickstarts' ``example_lab``
has no host by this name.
"""

EXAMPLE_PROBE_COMMAND = f"otto --lab {EXAMPLE_LAB_NAME} host <id> probe"
"""The probe a new lab's next steps ask for, once per Unix host, with a literal ``<id>``.

The ``otto init`` panel and the scaffolded lab README both print it.
"""

EXAMPLE_INVENTORY_KEY = "device-01.lab.example"
"""The inventory key the scaffold's three files share — the machine's own name, never an otto id.

``.example`` is the reserved documentation TLD, as ``192.0.2.1`` is TEST-NET.
"""

EXAMPLE_ADDRESS = "192.0.2.1"
"""The example host's address, in either lab layout."""

EXAMPLE_CREDS: list[dict[str, str]] = [{"login": "admin", "password": "CHANGE_ME"}]
"""The example host's creds, in either lab layout; ``CHANGE_ME`` is a placeholder."""

EXAMPLE_HOST_FIELDS = {
    "os_type": "unix",
    "valid_terms": ["ssh"],
    "valid_transfers": ["scp", "sftp"],
}
"""The otto-specific fields of the example host, which lab.json carries in either layout."""

EXAMPLE_HOST_ENTRY = {"inventory": EXAMPLE_INVENTORY_KEY, **EXAMPLE_HOST_FIELDS}
"""The example host, referenced; its address and creds come from inventory.json and creds.json."""

INLINE_HOST_ENTRY = {"ip": EXAMPLE_ADDRESS, **EXAMPLE_HOST_FIELDS, "creds": EXAMPLE_CREDS}
"""The example host, inline (``otto init --inline-hosts``); it carries its own address and creds."""

_ELEMENT_COMMENT_HEAD = (
    "Example element — replace these values. An element is the smallest unit that "
    "joins a lab: 'labs' lists regex patterns full-matched against lab names, and "
    "'hosts' are the machines/boards it holds. Full schema: "
    "https://otto-sh.readthedocs.io/en/stable/configuration/lab-config.html"
    " or `otto schema export`. The host below "
)

EXAMPLE_ELEMENT_ENTRY = {
    "_comment": (
        _ELEMENT_COMMENT_HEAD + "is REFERENCED: its 'inventory' value is the machine's own name "
        "(typically its DNS hostname), never an otto id; its address lives in inventory.json "
        "and its creds in creds.json under that key."
    ),
    "name": EXAMPLE_HOST_ID,
    "labs": [EXAMPLE_LAB_NAME],
    "hosts": [EXAMPLE_HOST_ENTRY],
}

_LAB_COMMENT_HEAD = (
    "otto lab database: 'labs' declares each lab (its reservable resources and "
    "metadata); 'elements' groups hosts and says which labs they join; 'links' "
    "declares data-plane routes (see "
    "https://otto-sh.readthedocs.io/en/stable/configuration/lab/links.html#links). "
    "Keys starting with _ are comments; $schema wires editor autocomplete. "
)

LAB_JSON_TEMPLATE: dict[str, Any] = {
    "$schema": "../.otto/schemas/lab.schema.json",
    "_comment": (
        _LAB_COMMENT_HEAD + 'A host that says "inventory" gets its machine facts from '
        "inventory.json and its creds from creds.json under that key; everything "
        "otto-specific stays here, and a creds entry here overrides the same login below it."
    ),
    "labs": {EXAMPLE_LAB_NAME: {"resources": [EXAMPLE_HOST_ID]}},
    "elements": [EXAMPLE_ELEMENT_ENTRY],
    "links": [],
}

INLINE_LAB_JSON_TEMPLATE: dict[str, Any] = {
    **LAB_JSON_TEMPLATE,
    "_comment": (
        _LAB_COMMENT_HEAD + "Every host here is inline: it carries its own address and creds, "
        "so otto writes this file at mode 0600; keep it that way, or out of version control. "
        "Replace CHANGE_ME."
    ),
    "elements": [
        {
            **EXAMPLE_ELEMENT_ENTRY,
            "_comment": (
                _ELEMENT_COMMENT_HEAD + "is INLINE: it carries its own 'ip' and 'creds'. otto's "
                "preferred layout keeps them in inventory.json and creds.json under an "
                "inventory key; to move a host there, see "
                "https://otto-sh.readthedocs.io/en/stable/configuration/inventory.html"
            ),
            "hosts": [INLINE_HOST_ENTRY],
        }
    ],
}
"""``otto init --inline-hosts``'s lab.json, the referenced template with the host inline."""

INVENTORY_JSON_TEMPLATE: dict[str, Any] = {
    "$schema": "../.otto/schemas/inventory.schema.json",
    "_comment": (
        "Machine facts by inventory key — true whatever tool asks. Only the fields "
        "[inventory] supplies may appear; the rest stay in lab.json. Never rename a key: "
        "every lab.json entry naming it breaks."
    ),
    EXAMPLE_INVENTORY_KEY: {"ip": EXAMPLE_ADDRESS},
}

CREDS_JSON_TEMPLATE: dict[str, Any] = {
    "$schema": "../.otto/schemas/creds.schema.json",
    "_comment": (
        "Credentials by inventory key: the lowest layer. An entry with the same login in "
        "inventory.json or lab.json overrides these field by field. Replace CHANGE_ME; keep "
        "this file out of version control or at mode 0600."
    ),
    EXAMPLE_INVENTORY_KEY: EXAMPLE_CREDS,
}

PROJECT_LAB_SOURCE_TEMPLATE = """\
# Host-data sources, read in order — later sources override earlier ones per
# host record (a warning names both). The built-in "json" backend reads
# lab.json from directories, or a .json file directly; custom backends are
# selected by registered name with their kwargs inline. See
# https://otto-sh.readthedocs.io/en/stable/configuration/host-sources.html
[[lab.sources]]
backend = "json"
paths = ["lab_data"]
"""
"""The settings' project-declared lab source, the ``{lab_sources}`` of ``SETTINGS_TEMPLATE``
without ``--lab-source``: the example ``lab_data`` directory. It owns the newline that ends
its last line and no blank line after it.
"""

LAB_SOURCE_REFERENCE_TEMPLATE = """\
# "{name}" is a user lab source: declared once in your user settings file
# (~/.otto/settings.toml) and shared by every project that references it. See
# https://otto-sh.readthedocs.io/en/stable/configuration/host-sources.html#choosing-where-a-lab-source-lives
{reference}
# Add when you have lab data coupled to this project:
{project_source}"""
"""The ``{lab_sources}`` of ``SETTINGS_TEMPLATE`` under ``otto init --lab-source NAME=PATH``:
``{reference}``, the entry referencing user lab source ``{name}``, then ``{project_source}``, the
``PROJECT_LAB_SOURCE_TEMPLATE`` commented out. Ends as that block does.
"""

INVENTORY_TABLES_TEMPLATE = """\
[inventory]
backend = "json"
path = "lab_data/inventory.json"
supplies = ["ip"]

# [creds] is optional: without it, creds come from inventory records and
# lab.json alone. Other backends: netbox for [inventory] (below), and any
# registered name for either table.
[creds]
backend = "json"
path = "lab_data/creds.json"
"""
"""The settings' live ``[inventory]`` and ``[creds]`` tables, the ``{inventory_tables}`` of
``SETTINGS_TEMPLATE``. It owns the newline that ends its last line and no blank line after it;
``otto init --inline-hosts`` writes it commented out.
"""

LAB_README_BODY = (
    """\
## `lab.json`

It is a JSON object with three sections, each optional:

- **`labs`** — the table of labs this file declares, keyed by lab name. A lab
  exists only once some file declares it; `--lab`/`OTTO_LAB` selects one by
  name.
- **`elements`** — the things that hold hosts: a device, a board, a VM. Each
  element says which labs it joins and carries its own host entries. The
  scaffolded `lab.json` has one example element; edit or replace it, and add
  as many more as your lab needs.
- **`links`** — declared data-plane routes between hosts (routes not used for
  ssh/telnet access, carrying UDP/HTTP/RTP/etc.). Empty by default; see the
  `links` section below.

Older otto projects listed every host in a top-level `hosts` array. That shape is
gone: otto refuses a `lab.json` that still has one and names where each field
moved. To migrate an older file, see
<https://otto-sh.readthedocs.io/en/stable/configuration/lab/migrating.html#migrating-from-the-hosts-array>.

## The `labs` table

Each key is a lab name; its value declares what belongs to the lab as a whole:

- **`resources`** — the reservation identifiers this lab claims, so two
  sessions cannot take the same physical bench at once. These are declared,
  never derived from the hosts: two labs that share elements contend only if
  they declare a resource identifier in common (`otto init` warns when they
  do not).
- **`metadata`** — an opaque object for your own data; otto never reads it.

An empty value (`{}`) is a perfectly good declaration — it says the lab
exists and reserves nothing.

## Fields in the example element

- **`name`** — the element's name, and the base of the id otto derives for
  each host it holds. This is the name you pass to `--lab`-scoped commands
  and `get_host()`.
- **`id`** — an optional non-negative integer the author assigns to the
  element — data otto carries as `host.element.id` and never uses for
  identity.
- **`labs`** — the labs this element joins, written as regular expressions
  FULL-matched against declared lab names: `"bench"` does not match
  `"bench-2"`; write `"bench.*"` for that, or `".*"` to join every declared
  lab. At least one pattern is required — an element that joins nothing is a
  mistake, not an empty element.
- **`metadata`** — an opaque object shared by this element's hosts, reached
  as `host.element.metadata`; otto never reads it.
- **`hosts`** — one or more host entries. Each is validated against a
  pydantic spec before otto will use it (`UnixHostSpec` /
  `EmbeddedHostSpec`, see
  <https://otto-sh.readthedocs.io/en/stable/configuration/lab/host-fields.html#per-host-fields>).

## Fields in the example host entry

- **`inventory`** or **`ip`** — a referenced host names its inventory key;
  an inline host carries its own address in `ip` instead.
- **`os_type`** — `"unix"` for a UnixHost-backed entry (SSH/telnet-capable
  Linux/BSD-like systems), `"busybox"` for a BusyBox userland (ash framing,
  no bash, the shell transfer first) or `"embedded"` for an
  EmbeddedHost-backed entry (Zephyr and similar). Determines which spec class validates the rest of
  the entry.
- **`valid_terms`** — the ordered menu of term backends this host supports
  (e.g. `"ssh"`, `"telnet"`). The first entry is the default unless a
  `[host_preferences]` selector in `settings.toml` overrides it.
- **`valid_transfers`** — the ordered menu of file-transfer backends this
  host supports (e.g. `"scp"`, `"sftp"`, `"ftp"`, `"nc"`). Same
  first-entry-is-default rule as `valid_terms`.
- **`creds`** — optional on a referenced host: entries here layer over the
  same login in `inventory.json` and `creds.json`; an inline host lists every
  `{"login": ..., "password": ...}` here, the first being the default login.
- **`metadata`** — an opaque object for your own per-host data; otto never
  reads it.

`element`, `element_id` and `labs` are NOT host fields any more: identity
lives on the element (`name`), its data on `id` and `metadata`, membership on
the element's `labs` patterns. otto rejects a host entry carrying any of
them, naming the key.
`resources` may be declared on the lab (`labs` table), the element, or the
host — see the reservation docs.

Interfaces (when present) are keyed by their network-device name (`eth0`,
`eth1`, …), so impairment/capture can read the device straight off the key.

## Fields in a `links` entry

Each `links` entry describes one data-plane route between two hosts:

- **`endpoints`** — exactly two, each `{"host": <id>, "interface": <netdev>}`.
  `interface` is required only when the host defines more than one interface;
  with one (or none) otto assumes it and its IP.
- **`protocol`** — optional, defaults to `"tcp"`. Informational for declared
  links (documents what the route carries: udp/http/rtp/…).
- **`name`** — optional friendly handle; the id is otherwise derived from the
  endpoints.

A link belongs to every lab either endpoint belongs to, so it may span labs.

## Keys starting with `_`

`lab.json` is plain JSON, which has no comment syntax. Any key beginning
with `_` (like `_comment` above) is stripped before validation, so it is
otto's sanctioned way to leave a note inline — at the top level, inside the
`labs` table, and inside element/host/link entries. Use it freely.

## Where to go next

- Every host field, and the full `lab.json` reference:
  <https://otto-sh.readthedocs.io/en/stable/configuration/lab-config.html>
  (the reference the doctor keeps complete — a field otto accepts but that
  page omits is a bug)
- Machine-readable schema (for editor validation or codegen):
  `otto schema export`
- Confirm otto sees your hosts once you've edited this file:
  `otto lab show example_lab --depth 1`
- Then probe each Unix host, BusyBox included, and paste the pin it prints
  into its entry: `"""
    + EXAMPLE_PROBE_COMMAND
    + """`
  (what the pin looks like and where it goes:
  <https://otto-sh.readthedocs.io/en/stable/configuration/lab/probing-hosts.html>)
"""
)
"""The lab README after its head, the ``lab.json`` reference both lab layouts share."""

LAB_README_TEMPLATE = (
    """\
# lab_data/

Three files, one key. `otto init` wrote them together and they describe one
example host between them:

- **`lab.json`** — otto's lab database: the `labs` table, the `elements` that
  hold host entries, and `links`. Everything otto-specific about a host lives
  here (`os_type`, the term/transfer menus, `hop`, …). The example host does
  not carry an address or a password: it says `"inventory": "<key>"` instead.
- **`inventory.json`** — machine facts by inventory key, true whatever tool
  asks: the address today, interfaces and location once you widen `supplies`
  in `.otto/settings.toml`. Only the fields `supplies` lists may appear here.
- **`creds.json`** — credentials by the same inventory key. Written at mode
  `0600`; keep it that way, or out of version control. Optional: without the
  `[creds]` table, creds come from `inventory.json` records or `lab.json`.

The **inventory key** is the only thing the files share. It is the machine's
own name — typically its DNS hostname — and never an otto id or element name;
renaming one breaks every `lab.json` entry that names it.

**Creds compose by login: lab.json over inventory.json over creds.json,
field by field.** An entry in a higher file overrides the fields it states
for the same login and cannot remove one (`null` states nothing); lab.json's
order is the login order (the first entry is the default login). A cred
change you want to try before the team's files change goes in `lab.json`.
The full rules, the other backends (NetBox, your own store) and the
`~/.otto/settings.toml` home for a shared inventory are in
<https://otto-sh.readthedocs.io/en/stable/configuration/inventory.html>.

"""
    + LAB_README_BODY
)
"""The three-file lab area's README."""

INLINE_LAB_README_TEMPLATE = (
    """\
# lab_data/

One file: `lab.json` holds every host with its address and creds inline, and
otto writes it at mode 0600. otto's preferred layout keeps them in separate
sources (`inventory.json`, `creds.json`, joined by an inventory key). To move
a host there, see
<https://otto-sh.readthedocs.io/en/stable/configuration/inventory.html>.
The `CHANGE_ME` password is a placeholder.

"""
    + LAB_README_BODY
)
"""``otto init --inline-hosts``'s lab README, for one file with its hosts inline."""

TEST_EXAMPLE_TEMPLATE = '''\
"""Example otto tests — run hostless so they pass out of the box."""

import logging

import pytest

from otto import OttoContext
from {init_module} import ProjectOptions, SuiteOptions

logger = logging.getLogger(__name__)


class TestExample:
    """A minimal test class: `otto test TestExample` runs every test in it."""

    @pytest.fixture(scope="class", autouse=True)
    @classmethod
    def banner(cls, ctx: OttoContext) -> str:
        """Class-wide setup: runs once, before the class's first test.

        A fixture defined ON the class at class scope is a classmethod. Make it
        `async` and it runs on the run's one event loop, like every test — open
        host sessions here, `yield` them, and close them after the yield.
        `ctx.options(ProjectOptions)` holds this run's `--{option_prefix}-message`.
        """
        text = ctx.options(ProjectOptions).{field_prefix}_message
        logger.info("tests starting: %s", text)
        return text

    async def test_logs_message(self, banner: str, project_marker: str) -> None:
        logger.info(banner)
        assert project_marker == "from-conftest"

    async def test_expect_and_artifacts(
        self, ctx: OttoContext, expect, test_dir
    ) -> None:
        """`expect` records a failure without stopping the test; `test_dir` is this
        test's own artifact directory under the run's output dir. The file's name
        is `--{option_prefix}-note`, a flag only `otto test` takes."""
        expect(len("otto") == 4, msg="four letters")
        note = test_dir / ctx.options(SuiteOptions).{field_prefix}_note
        note.write_text(ctx.options(ProjectOptions).{field_prefix}_message)
        assert note.exists()


def test_example_function() -> None:
    """Plain pytest functions run too: `otto test test_example_function`."""
    assert True
'''

CONFTEST_TEMPLATE = '''\
"""Project-wide fixtures — available to every test under tests/ (any depth)."""

import pytest


@pytest.fixture
def project_marker() -> str:
    """Trivial example fixture the scaffolded tests consume."""
    return "from-conftest"


# Fixtures can hand tests live lab hosts. Class scope = opened once per test
# class, shared by every test in it, closed after the last (a conftest fixture is a
# plain function — no @classmethod needed). Every test and async fixture runs
# on one session-wide event loop, so no fixture needs a loop_scope. Uncomment
# once your lab_data/ is real:
# import pytest_asyncio
#
# @pytest_asyncio.fixture(scope="class")
# async def primary_host():
#     from otto.lab import get_host
#
#     host = get_host("example-device")
#     yield host
#     await host.close()
#
# get_host() is for one particular device. To act on a group, walk the fleet
# with all_hosts() and narrow it with a filter function (or pattern=re.compile(...),
# a full match on the host id). The code stays the same whatever the lab holds.
# See https://otto-sh.readthedocs.io/en/stable/setup/selecting-hosts.html
#
# @pytest.fixture(scope="class")
# def fleet():
#     from otto.lab import all_hosts
#
#     return list(all_hosts(filter=lambda h: h.id.startswith("router")))
#
# A test class pinned to a loop of its own, @pytest.mark.asyncio(loop_scope="class"),
# can't use a host the session loop already owns.
# get_host() returns one shared instance per host, so a host any unpinned test
# has used stays on the session loop until the run ends; with random test order
# that depends on order. Pin a class only around hosts nothing unpinned uses.
# An async fixture its tests use should carry the same pin, e.g.
# @pytest_asyncio.fixture(scope="class", loop_scope="class"); an unpinned one
# runs on the session loop. A module- or session-scoped fixture pinned to
# loop_scope="class" fails at setup with pytest-asyncio's ScopeMismatch.
'''

INSTRUCTIONS_TEMPLATE = '''\
"""{name} instructions: this project's init module.

settings.toml's `init` names this module, so otto imports it at startup for
every command. That makes it the place to register things: options classes,
instructions, backends. A test file or conftest may import from it, but may
not register anything itself.
"""

import logging
from typing import Annotated

import typer

import otto
from otto import OttoContext
from otto.instructions import instruction

logger = logging.getLogger(__name__)


# Options classes: `@otto.options` makes each a pydantic dataclass, so every
# field is validated, and its `verbs=` names the commands that take its fields
# as flags. A test or an instruction reads the values with
# `ctx.options(<class>)`, importing the class from this module; code with no
# `ctx`, such as a product's `install`, reads them with
# `otto.get_options(<class>)`. The four below are the four kinds. Their flags
# and the instruction names start with this project's name, so they never
# clash with another project's on the same OTTOPATH. See
# https://otto-sh.readthedocs.io/en/stable/setup/options-classes.html


@otto.options(verbs=otto.EVERY_VERB)
class ProjectOptions:
    """Flags every otto command takes: `otto test`, `otto run`, `otto host`, ..."""

    {field_prefix}_message: Annotated[
        str,
        typer.Option(
            "--{option_prefix}-message", help="Message the sample tests and instructions log."
        ),
    ] = "hello from {name}"


@otto.options(verbs=["test"])
class SuiteOptions:
    """Flags only `otto test` takes."""

    {field_prefix}_note: Annotated[
        str,
        typer.Option("--{option_prefix}-note", help="File the sample test writes the message to."),
    ] = "message.txt"


@otto.options(verbs=["run"])
class RunOptions:
    """Flags every `otto run` instruction takes."""

    {field_prefix}_loud: Annotated[
        bool,
        typer.Option(
            "--{option_prefix}-loud/--no-{option_prefix}-loud", help="Uppercase the message."
        ),
    ] = False


@otto.options(verbs=["run {option_prefix}-smoke"])
class SmokeOptions:
    """Flags only `otto run {option_prefix}-smoke` takes."""

    {field_prefix}_times: Annotated[
        int, typer.Option("--{option_prefix}-times", help="Times to log the message.")
    ] = 1


# A product hook or a host method reads the same values under every command
# that covers the class (`otto host <id> install` too):
#
#     otto.get_options(ProjectOptions).{field_prefix}_message


# `install`, `uninstall`, `cleanup`, `get-logs`, `install-tools`,
# `uninstall-tools` and `status` already exist — otto registers them for every
# lab, over your registered products. They are PROJECT INSTRUCTIONS: one body
# per project, walked in dependency order. Do NOT define standalone
# instructions with those names here: they are refused at startup.
#
# To give `install` (or another of them) a flag of its own, register a class
# for that one instruction, and read it with `otto.get_options` in your
# product's `install`:
#
#     @otto.options(verbs=["run install"])
#     class InstallChannel:
#         {field_prefix}_channel: Annotated[
#             str, typer.Option("--{option_prefix}-channel", help="Release channel.")
#         ] = "stable"
#
#     # in the product's install(self, host):
#     #     channel = otto.get_options(InstallChannel).{field_prefix}_channel
#
# See https://otto-sh.readthedocs.io/en/stable/setup/options-classes.html#an-option-for-one-instruction
#
# To change what one does for this project, subclass ProjectActions and
# register it from this module. An override's options class is otto's own for
# that name, or a subclass of it:
#
#     from otto.project import (
#         InstallOptions,
#         ProjectActions,
#         register_project_actions,
#     )
#
#     @register_project_actions
#     class MyProjectActions(ProjectActions):
#         @instruction(options=InstallOptions)
#         async def install(self, opts: InstallOptions):
#             ...                       # your work before otto's install
#             return await super().install(opts)
#
# One override point, so `otto run install`, a script, a test, and an
# ensure("installed") marker all run the new body.
# See https://otto-sh.readthedocs.io/en/stable/cli/run/defaults.html


@instruction("{option_prefix}-smoke")
async def smoke(ctx: OttoContext) -> None:
    """Log the project-wide message — replace with your first real instruction.

    It reads three classes' flags with `ctx.options`:
    `--{option_prefix}-message` (every command), `--{option_prefix}-loud` (every
    instruction) and `--{option_prefix}-times` (this instruction alone).
    """
    message = ctx.options(ProjectOptions).{field_prefix}_message
    loud = ctx.options(RunOptions).{field_prefix}_loud
    for _ in range(ctx.options(SmokeOptions).{field_prefix}_times):
        logger.info(message.upper() if loud else message)


@instruction("{option_prefix}-wave")
async def wave(ctx: OttoContext) -> None:
    """Log the project-wide message once.

    It takes `--{option_prefix}-message` and `--{option_prefix}-loud`;
    `--{option_prefix}-times` is `{option_prefix}-smoke`'s alone.
    """
    message = ctx.options(ProjectOptions).{field_prefix}_message
    loud = ctx.options(RunOptions).{field_prefix}_loud
    logger.info(message.upper() if loud else message)


# An instruction can walk every host the lab holds with all_hosts(), and narrow
# the walk with a comprehension. The code is the same for two hosts or twenty,
# and a host added later is picked up without an edit. Uncomment once your
# lab_data/ is real. Use get_host("<id>") instead for one particular device.
# See https://otto-sh.readthedocs.io/en/stable/setup/selecting-hosts.html
#
# @instruction()
# async def uptime_everywhere() -> None:
#     """Log the uptime of every router in the lab."""
#     from otto.lab import all_hosts
#
#     for host in [h for h in all_hosts() if h.id.startswith("router")]:
#         result = (await host.run("uptime")).only.output
#         logger.info("%s: %s", host.id, result)
'''

VSCODE_SETTINGS_TEMPLATE = r"""{
  "json.schemas": [
    { "fileMatch": ["**/lab.json"], "url": "./.otto/schemas/lab.schema.json" },
    { "fileMatch": ["**/reservations.json"], "url": "./.otto/schemas/reservations.schema.json" },
    { "fileMatch": ["**/inventory*.json"], "url": "./.otto/schemas/inventory.schema.json" },
    { "fileMatch": ["**/creds*.json"], "url": "./.otto/schemas/creds.schema.json" }
  ],
  "evenBetterToml.schema.associations": {
    ".*/settings\\.toml$": "./.otto/schemas/settings.schema.json"
  }
}
"""

VSCODE_EXTENSIONS_TEMPLATE = """\
{
  "recommendations": ["tamasfe.even-better-toml"]
}
"""

KMODCOV_DEV_TOOL_TEMPLATE = """\

# otto_kmodcov: the kernel-module coverage library, vendored at {kmodcov_dir} by
# `otto init --kmodcov` (re-run it, or `otto cov kmodcov export {kmodcov_dir}`, after
# upgrading otto). Your build system builds it against each kernel your
# lab's hosts run — see
# https://otto-sh.readthedocs.io/en/stable/cli/cov/instrumenting/kernel-modules.html
# — and one dev-tool entry per kernel names the built .ko and the hosts it
# belongs on. A kmod product whose coverage is 'module' loads it on demand;
# `cleanup` removes it after the products. Add an entry like this one, filled
# in, to the list in .otto/dev_tools.jsonnet (not to this file):
#   {{
#     name: 'kmodcov-<kernel release>',
#     kind: 'kmodcov',
#     artifact: 'build/kmodcov-<kernel release>/lib/otto_kmodcov.ko',
#     source: '{kmodcov_dir}',
#     match: {{ id: '<host id regex>' }},
#   }},
"""
"""The block ``otto init --kmodcov`` appends to ``settings.toml``: prose comments only.

The entry is shown in the dev-tool list's Jsonnet, every line a ``# `` comment,
so no line uncomments into TOML (a ``[[dev_tools]]`` array would be deprecated,
and a second source beside ``.otto/dev_tools.jsonnet``). Its ``kind: 'kmodcov'``
line is how a second run finds it (``otto.init.areas._kmodcov_wired``)."""

KMODCOV_STARTER_KBUILD_TEMPLATE = """\
# A consumer of otto_kmodcov, next to its own sources. The sentinels go FIRST
# and LAST in the object list (they bracket the gcov constructors the
# library walks), every instrumented object takes $(KMODCOV_CFLAGS), and the
# module's Makefile passes KMODCOV=<the built library's directory> and
# KBUILD_EXTRA_SYMBOLS=$(KMODCOV)/Module.symvers. Copy beside your module,
# rename to Kbuild, and replace <module> and the object list.
KMODCOV ?= $(src)/../{kmodcov_dir_name}
-include $(KMODCOV)/consumer.mk
obj-m := <module>.o
<module>-y := kmodcov_begin.o <your objects> kmodcov_end.o
CFLAGS_<your first object>.o += $(KMODCOV_CFLAGS)
"""

KMODCOV_STARTER_README_TEMPLATE = """\
# otto_kmodcov consumer starter

`kmodcov_begin.c` and `kmodcov_end.c` are the two sentinel translation units a
coverage-instrumented module links first and last. `Kbuild.example` shows
the Kbuild fragment. The library itself is vendored at `{kmodcov_dir}`
(`otto cov kmodcov check {kmodcov_dir}` compares it with the installed otto).

The three steps a module takes — sentinels, flags, macros — and how otto
loads the library before the module and removes it at cleanup are on the
kernel-modules page of otto's docs:
<https://otto-sh.readthedocs.io/en/stable/cli/cov/instrumenting/kernel-modules.html>.
"""

EMBEDDED_GCOV_SETTINGS_TEMPLATE = """\

# embedded-gcov: otto's patch to NASA's embedded-gcov runtime, written to
# {embedded_gcov_dir} by `otto init --embedded-gcov` (re-run it, or
# `otto cov embedded-gcov export {embedded_gcov_dir}`, after upgrading otto).
# The runtime itself is not shipped: apply the patch to your own checkout. It
# needs a GNU compiler and the gcov format — see
# https://otto-sh.readthedocs.io/en/stable/cli/cov/instrumenting/embedded.html
# — and `build_dir` names the build tree holding the .gcno files the report
# decodes the board's counters against. Uncomment and fill in:
#[coverage.embedded]
#build_dir = "<build tree holding the .gcno files>"
"""

EMBEDDED_GCOV_STARTER_README_TEMPLATE = """\
# embedded-gcov consumer starter

`cov_entry.c` is a starting point for an embedded coverage extension: the
embedded-gcov runtime and the three entry points otto drives (`cov_init`,
`cov_dump`, `cov_reset`), compiled into one translation unit. It needs a GNU
compiler and the gcov format. Copy it beside your sources and put the code to
measure in the same translation unit.

otto's patch to the embedded-gcov runtime is written to `{embedded_gcov_dir}`
(`otto cov embedded-gcov check {embedded_gcov_dir}` compares it with the
installed otto). Applying it to your embedded-gcov checkout, building the
extension, and the entry points' lifecycle are on the embedded page of otto's
docs:
<https://otto-sh.readthedocs.io/en/stable/cli/cov/instrumenting/embedded.html>.
"""
