"""``scripts/kind_checks.py``: every spelling of a check of a kind is found, and nothing else.

Each row is a module of its own beside a small library of stock constants, so
imports and module bindings resolve as they do in the tree. A row expects the
places it counts (``rule:kind``), none, a refused chain, or "not followed by
contract": a form the module's docstring says it does not follow, held here so
the contract and the code cannot drift apart. The tie tests read what otto
ships in a fresh interpreter and require the check's tables to name exactly
that.
"""

import ast
import json
import subprocess
import sys

import pytest

from scripts import kind_checks as kc
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

_SHORT = {
    kc.HOST_RULE: "H",
    kc.FRAME_RULE: "F",
    kc.CONNECTION_RULE: "C",
    kc.FAMILY_RULE: "Y",
    kc.FRAME_NAME_RULE: "N",
    kc.FACT_RULE: "K",
    kc.CELL_RULE: "A",
}

LIBRARY = {
    "src/otto/__init__.py": "",
    "src/otto/host/__init__.py": "",
    "src/otto/host/engine.py": (
        '_LOGIN_TERMS = frozenset({"ssh", "telnet"})\n'
        '_SSH = "ssh"\n_TELNET = "telnet"\n_CONSOLE = "console"\n'
        '_TFTP = "tftp"\nREBOUND = "ssh"\nREBOUND = "custom"\n'
        'if flag:\n    GUARDED = "ssh"\n'
        'class Names:\n    SECURE = "ssh"\n'
    ),
    "src/otto/host/builtin_hosts.py": 'BUILTIN_LOCAL_HOST_ID = "local"\n',
    "src/otto/tunnel/__init__.py": "",
    "src/otto/tunnel/_tunnel_rows.py": (
        'from otto.host import UnixHost\n_ADD_TOOLS = ["bash", UnixHost]\n'
    ),
    "tests/__init__.py": "",
    "tests/conformance/__init__.py": "",
    "tests/conformance/_entry.py": 'UNIX, EMBEDDED = "unix", "embedded"\n_SSH = "ssh"\n',
}
HEADER = (
    "from otto.host import (\n"
    "    DockerContainerHost, EmbeddedHost, LocalHost, RemoteHost, UnixHost, ZephyrHost,\n"
    "    AshFrame, BashFrame, RawFrame, ZephyrFrame, ZephyrSerialFrame,\n"
    ")\n"
    "from otto.host.engine import _LOGIN_TERMS, _SSH, _TELNET, _CONSOLE\n"
    "from otto.host import engine\n"
    "from tests.conformance._entry import UNIX, EMBEDDED\n"
)
CHAIN = "chain"
NOT_FOLLOWED = "not followed by contract"

ROWS = [
    # A place: any comparison, isinstance and issubclass, a case pattern.
    ("equal", 'ok = term == "ssh"', ["C:ssh"]),
    ("is", "ok = type(h) is UnixHost", ["H:UnixHost"]),
    ("membership", 'ok = "ssh" in host.valid_terms', ["C:ssh"]),
    ("subset", 'ok = allowed <= {"unix"}', ["Y:unix"]),
    ("isinstance", "ok = isinstance(frame, (BashFrame, AshFrame))", ["F:AshFrame", "F:BashFrame"]),
    ("issubclass's first operand", "ok = issubclass(UnixHost, cls)", ["H:UnixHost"]),
    ("a stock class's attribute", "ok = name == BashFrame.type_name", ["F:BashFrame.type_name"]),
    (
        "a dotted stock class",
        "import otto.host\nok = isinstance(h, otto.host.ZephyrHost)",
        ["H:ZephyrHost"],
    ),
    ("case value", 'match term:\n    case "ssh":\n        pass', ["C:ssh"]),
    ("case class", "match f:\n    case BashFrame():\n        pass", ["F:BashFrame"]),
    ("case keyword", 'match spec:\n    case HostSpec(os_type="unix"):\n        pass', ["Y:unix"]),
    ("case mapping", 'match data:\n    case {"ssh": port}:\n        pass', ["C:ssh"]),
    ("case capture", "match cls:\n    case BashFrame:\n        pass", []),
    ("dict keys", 'ok = term in {"ssh": 22, "telnet": 23}', ["C:ssh", "C:telnet"]),
    ("nested collection", 'ok = (term, x) in {("ssh", "scp")}', ["C:scp", "C:ssh"]),
    ("starred member", 'ok = term in (*_LOGIN_TERMS, "custom")', ["C:ssh", "C:telnet"]),
    ("union", "ok = isinstance(h, UnixHost | LocalHost)", ["H:LocalHost", "H:UnixHost"]),
    ("f-string without placeholder", 'ok = term == f"ssh"', ["C:ssh"]),
    ("zephyr counts as a family", 'ok = "zephyr" == x', ["Y:zephyr"]),
    ("one place per distinct value", 'ok = term in ("ssh", "ssh")', ["C:ssh"]),
    ("two nodes, two places", 'ok = term == "ssh" or b == "ssh"', ["C:ssh", "C:ssh"]),
    ("a chain", 'ok = a.term == "ssh" == b.term', CHAIN),
    ("a chain whose excluded operand is elsewhere", 'ok = opts.dial == mode == "ssh"', CHAIN),
    ("a name inside an operand", 'ok = 0 < ports["ssh"] <= 65535', []),
    ("prose", 'why = "sudo is unavailable"', []),
    ("passing a name on", 'host = UnixHost(term="ssh")', []),
    # Names that are followed.
    ("a module constant", "ok = term == _CONSOLE", ["C:console"]),
    ("a module collection", "ok = v.protocol in _LOGIN_TERMS", ["C:ssh", "C:telnet"]),
    ("a constant bound here", 'TERMS = ("ssh", "custom")\nok = term in TERMS', ["C:ssh"]),
    ("literal unpacking", 'SSH, TELNET = ["ssh", "telnet"]\nok = term == SSH', ["C:ssh"]),
    ("a constant bound to an import", "SECURE = _SSH\nok = term == SECURE", ["C:ssh"]),
    ("renamed on import", "from otto.host.engine import _SSH as S\nok = term == S", ["C:ssh"]),
    ("a module attribute", "ok = term == engine._SSH", ["C:ssh"]),
    ("a module path", "import otto.host.engine\nok = term == otto.host.engine._SSH", ["C:ssh"]),
    (
        "a module binding in a function",
        'T = ("ssh",)\ndef f(term):\n    return term in T',
        ["C:ssh"],
    ),
    (
        "a function's own import",
        "def f(term):\n    from otto.host.engine import _SSH as S\n    return term == S",
        ["C:ssh"],
    ),
    (
        "a stock class renamed on import",
        "from otto.host import BashFrame as B\nok = isinstance(f, B)",
        ["F:BashFrame"],
    ),
    ("a class bound once", "B = BashFrame\nok = name == B.type_name", ["F:BashFrame.type_name"]),
    # Names that are not.
    (
        "a module's own class spelled like a stock one",
        "class RawFrame:\n    pass\nok = isinstance(f, RawFrame)",
        [],
    ),
    ("a parameter", 'T = "ssh"\ndef f(T):\n    return term == T', []),
    ("a local", 'T = "ssh"\ndef f():\n    T = "custom"\n    return term == T', []),
    ("a lambda parameter", 'T = "ssh"\nok = lambda T: term == T', []),
    ("a comprehension target", 'T = "ssh"\nok = [term == T for T in values]', []),
    ("a global statement", 'T = "ssh"\ndef f():\n    global T\n    return term == T', ["C:ssh"]),
    (
        "a default read outside its function",
        'T = "ssh"\ndef f(x=T == term, T=None):\n    pass',
        ["C:ssh"],
    ),
    ("rebound", 'T = "ssh"\nT = "custom"\nok = term == T', NOT_FOLLOWED),
    (
        "rebound where it is imported from",
        "from otto.host.engine import REBOUND\nok = term == REBOUND",
        NOT_FOLLOWED,
    ),
    ("bound under if", "from otto.host.engine import GUARDED\nok = term == GUARDED", NOT_FOLLOWED),
    (
        "a class attribute",
        "from otto.host.engine import Names\nok = term == Names.SECURE",
        NOT_FOLLOWED,
    ),
    ("unpacked from a name", 'PAIR = ("ssh", "telnet")\nA, B = PAIR\nok = term == A', NOT_FOLLOWED),
    (
        "an enclosing function's import",
        (
            "def f():\n    from otto.host.engine import _SSH\n"
            "    def g():\n        return term == _SSH"
        ),
        NOT_FOLLOWED,
    ),
    ("a wildcard import", "from otto.host.engine import *\nok = term == _TFTP", NOT_FOLLOWED),
    ("a key looked up by a kind", 'ok = {"ssh": 22}[host.term] == 22', NOT_FOLLOWED),
    ("a method on a kind's name", 'ok = host.term.startswith("ss")', NOT_FOLLOWED),
    ("a class's name as a string", 'ok = type(host).__name__ == "UnixHost"', NOT_FOLLOWED),
    # Values that only share a spelling.
    ("dial mode", 'ok = opts.dial == "ssh"', []),
    ("underlying protocol", 'ok = registry.connection_protocol(name) == "ssh"', []),
    ("banner service", 'match got.service:\n    case "ftp":\n        pass', []),
    ("a product's kind", 'ok = product.kind == "embedded"', []),
    ("a word the row does not excuse", 'ok = transfer.kind == "shell"', ["C:shell"]),
    (
        "a binding that is no kind",
        (
            "from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID\n"
            "ok = h == BUILTIN_LOCAL_HOST_ID"
        ),
        [],
    ),
    (
        "a class in an exempted binding",
        "from otto.tunnel._tunnel_rows import _ADD_TOOLS\nok = type(h) in _ADD_TOOLS",
        ["H:UnixHost"],
    ),
    # Facts named after a kind.
    ("a function named after a kind", "def _is_container(host):\n    pass", ["K:_is_container"]),
    ("a parameter named after a kind", "def f(is_zephyr):\n    pass", ["K:is_zephyr"]),
    ("a lambda parameter named after a kind", "f = lambda is_ssh: is_ssh", ["K:is_ssh"]),
    ("an assigned fact", 'is_zephyr_serial_frame = name == "x"', ["K:is_zephyr_serial_frame"]),
    ("a class field", "class Spec:\n    is_busybox: bool = False", ["K:is_busybox"]),
    ("an unpacked fact", "is_ssh, other = flags", ["K:is_ssh"]),
    ("a walrus fact", "if (is_ssh := detect(host)):\n    pass", ["K:is_ssh"]),
    ("an attribute fact", "self.is_console_term = True", ["K:is_console_term"]),
    (
        "a fact named for what it says",
        "is_docker_capable = True\ndef is_ssh_reachable(h):\n    pass",
        [],
    ),
    ("a fact read", "ok = host.is_unix", []),
]


def _check(body: str, path: str = "src/otto/m.py") -> kc.Result:
    return kc.check({**LIBRARY, path: HEADER + body + "\n"})


def _mine(result: kc.Result, path: str = "src/otto/m.py") -> "list[str]":
    return sorted(f"{_SHORT[p.rule]}:{p.kind}" for p in result.places if p.path == path)


@pytest.mark.parametrize("row", ROWS, ids=[r[0] for r in ROWS])
def test_each_spelling(row):
    _, body, expected = row
    result = _check(body)
    assert result.failed == []
    if expected == CHAIN:
        assert result.chains, "a chain that holds a stock value is refused"
        assert _mine(result) == [], "a refused chain has no place in the list"
        return
    assert not result.chains
    assert _mine(result) == ([] if expected == NOT_FOLLOWED else expected)


def test_a_stock_class_name_is_the_class_only_where_it_resolves_to_it():
    body = "ok = isinstance(h, UnixHost)\n"
    found = kc.check({**LIBRARY, "src/otto/n.py": body, "src/otto/host/unix_host.py": body})
    assert [(p.path, p.kind) for p in found.places] == [("src/otto/host/unix_host.py", "UnixHost")]


def test_a_relative_import_in_the_conformance_suite_resolves():
    result = _check("from ._entry import UNIX as U\nok = fam == U", "tests/conformance/test_x.py")
    assert _mine(result, "tests/conformance/test_x.py") == ["Y:unix"]


def test_a_hand_written_applicable_cell_is_a_place_in_the_conformance_suite_only():
    body = "def applicable_cell(cell):\n    return True"
    assert _mine(_check(body, "tests/conformance/test_x.py"), "tests/conformance/test_x.py") == [
        "A:applicable_cell"
    ]
    assert _mine(_check(body)) == []
    assert _mine(_check("def is_zephyr(h):\n    pass", "tests/conformance/test_x.py")) == []


def test_a_place_is_where_its_node_is_with_its_source_line():
    (place,) = [p for p in _check('\n\nok = term == "ssh"').places if p.path == "src/otto/m.py"]
    assert (place.line, place.source) == (HEADER.count("\n") + 3, 'ok = term == "ssh"')


def test_every_stock_value_of_every_vocabulary_is_found():
    """Each vocabulary is proven here, so the tree may reach zero places for any of them."""
    pairs = sorted((rule, value) for rule, values in kc.VOCABULARIES.items() for value in values)
    body = "\n".join(
        f"ok = isinstance(x, {value})" if rule in kc.CLASS_RULES else f"ok = x == {value!r}"
        for rule, value in pairs
    )
    mine = [p for p in _check(body).places if p.path == "src/otto/m.py"]
    assert sorted((p.rule, p.kind) for p in mine) == pairs


def test_a_binding_exemption_excuses_only_the_strings_it_names():
    result = _check("from otto.tunnel._tunnel_rows import _ADD_TOOLS\nok = tool in _ADD_TOOLS")
    key = "otto.tunnel._tunnel_rows._ADD_TOOLS"
    assert result.excused == {key: {"bash"}}
    assert _mine(result) == ["H:UnixHost"]


@pytest.mark.parametrize(
    "body",
    [
        "ok = isinstance(h, UnixHost | " + " | ".join(f"O{i}" for i in range(600)) + ")",
        "A0 = UnixHost\n"
        + "".join(f"A{i} = (A{i - 1}, A{i - 1})\n" for i in range(1, 17))
        + "ok = isinstance(h, A16)",
    ],
    ids=["a 600-member union", "a binding that doubles sixteen times"],
)
def test_a_long_union_and_a_doubling_binding_are_each_one_place(body):
    result = _check(body)
    assert result.failed == []
    assert _mine(result) == ["H:UnixHost"]


def test_a_file_the_check_cannot_read_or_analyse_fails_by_name_and_the_others_are_checked():
    result = kc.check(
        {
            **LIBRARY,
            "src/otto/broken.py": "def (:\n",
            "src/otto/deep.py": "ok = x" + ".a" * 100_000 + ' == "ssh"\n',
            "src/otto/latin.py": b'# -*- coding: latin-1 -*-\nok = term == "ssh"  # caf\xe9\n',
            "src/otto/notutf8.py": b'ok = term == "caf\xe9"\n',
            "src/otto/n.py": 'ok = term == "ssh"\n',
        }
    )
    assert [line.split(":")[:2] for line in result.failed] == [
        ["src/otto/broken.py", " SyntaxError"],
        ["src/otto/deep.py", " RecursionError"],
        ["src/otto/notutf8.py", " SyntaxError"],
    ]
    assert all("\n" not in line for line in result.failed)
    assert sorted((p.path, p.kind) for p in result.places) == [
        ("src/otto/latin.py", "ssh"),
        ("src/otto/n.py", "ssh"),
    ]


def test_a_path_in_scope_that_cannot_be_read_fails_by_name(tmp_path):
    (tmp_path / "src/otto/pkg.py").mkdir(parents=True)
    (tmp_path / "src/otto/a.py").write_text('ok = term == "ssh"\n')
    (tmp_path / "tests/conformance").mkdir(parents=True)
    result = kc.check(kc.scope_files(tmp_path))
    assert [line.split(":")[:2] for line in result.failed] == [
        ["src/otto/pkg.py", " IsADirectoryError"]
    ]
    assert [(p.path, p.kind) for p in result.places] == [("src/otto/a.py", "ssh")]


def test_a_lambda_in_an_annotation_that_is_never_evaluated_is_not_read():
    source = (
        "from __future__ import annotations\nfrom typing import Annotated\n"
        'def f(x: Annotated[str, lambda t: t == "ssh"]) -> None:\n    return x == "telnet"\n'
    )
    result = kc.check({**LIBRARY, "src/otto/m.py": source})
    assert [(p.kind, p.line) for p in result.places] == [("telnet", 4)]


# --- The tables name what otto ships ---------------------------------------------------------

_SHIPPED = """
import json, sys
sys.path.insert(0, sys.argv[1])
from tests._fixtures.otto_modules import import_otto_modules
from otto.host.command_frame import FRAME_CLASSES, CommandFrame
from otto.host.connections import TERM_BACKENDS
from otto.host.host import BaseHost
from otto.host.os_profile import BUILTIN_PROFILES, HOST_CLASSES
from otto.host.product import PRODUCT_KINDS
from otto.host.specs import HostSpec
from otto.host.transfer.registry import TRANSFER_BACKENDS

import_otto_modules()

def below(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from below(sub)

def shipped(cls):
    return {c.__name__: c.__module__ for c in below(cls) if c.__module__.split(".")[0] == "otto"}

print(json.dumps({
    "host_classes": shipped(BaseHost),
    "frame_classes": shipped(CommandFrame),
    "terms": sorted(TERM_BACKENDS.names()),
    "transfers": sorted(TRANSFER_BACKENDS.names()),
    "host_class_names": sorted(HOST_CLASSES.names()),
    "profiles": sorted(BUILTIN_PROFILES),
    "os_types": sorted({
        str(spec.model_fields["os_type"].default) for spec in [HostSpec, *below(HostSpec)]
    }),
    "frames": sorted(FRAME_CLASSES.names()),
    "product_kinds": sorted(PRODUCT_KINDS.names()),
}))
"""


@pytest.fixture(scope="module")
def shipped() -> "dict":
    """What otto ships, read in a fresh interpreter that imported every otto module.

    A child, so this suite's own registrations and imports are not counted, and
    importing every module leaves this process's ``sys.modules`` as it was.
    """
    out = subprocess.run(
        [sys.executable, "-c", _SHIPPED, str(CHECKOUT_ROOT)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return json.loads(out)


def conformance_families() -> "set[str]":
    """The families tests/conformance/_entry.py's ``family_of`` returns, as strings."""
    tree = ast.parse((CHECKOUT_ROOT / "tests" / "conformance" / "_entry.py").read_text())
    bound = {name: value for st in tree.body for name, value in kc.assigned(st)}
    (family_of,) = [
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "family_of"
    ]
    returned = {
        r.value.id
        for r in ast.walk(family_of)
        if isinstance(r, ast.Return) and isinstance(r.value, ast.Name)
    }
    values = [bound[name] for name in returned]
    assert values, "family_of returns no named family"
    assert all(isinstance(v, ast.Constant) for v in values)
    return {str(v.value) for v in values if isinstance(v, ast.Constant)}


def test_the_tables_name_every_class_and_name_otto_ships_and_where(shipped):
    assert shipped["host_classes"] == kc.HOST_CLASSES
    assert shipped["frame_classes"] == kc.FRAME_CLASSES
    assert set(shipped["terms"]) | set(shipped["transfers"]) == kc.CONNECTION_NAMES
    families = (
        set(shipped["host_class_names"])
        | set(shipped["profiles"])
        | set(shipped["os_types"])
        | conformance_families()
    )
    assert families == kc.FAMILY_NAMES
    # A frame name that is a family too ("zephyr") is counted once, as a family.
    assert set(shipped["frames"]) - kc.FAMILY_NAMES == kc.FRAME_NAMES


def test_the_product_kind_exclusion_names_only_stock_words_that_are_product_kinds(shipped):
    (row,) = [r for r in kc.NOT_A_KIND if r.ends_in == ".kind"]
    words = kc.CONNECTION_NAMES | kc.FAMILY_NAMES | kc.FRAME_NAMES
    assert row.words <= words & set(shipped["product_kinds"])


def test_a_fact_is_named_after_a_kind_by_any_word_or_run_of_words_of_the_tables():
    assert {"docker", "container", "docker_container", "zephyr_serial", "serial"} <= kc.FACT_WORDS
    for word in kc.FACT_WORDS:
        assert _mine(_check(f"is_{word}_host = True")) == [f"K:is_{word}_host"]


# --- The tree ----------------------------------------------------------------------------------


def test_the_tree_has_no_chain_and_every_exclusion_excuses_exactly_what_it_names():
    result = kc.check(kc.scope_files(CHECKOUT_ROOT))
    assert result.failed == []
    assert result.chains == []
    assert result.excused == {k: e.words for k, e in kc.NOT_A_KIND_BINDINGS.items()}
    assert result.reached == {row.ends_in: row.words for row in kc.NOT_A_KIND}
