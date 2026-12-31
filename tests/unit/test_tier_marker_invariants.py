"""Drift guards for the tier<->marker contract (Spec §5.3).

Run in the no-VM unit gate. G1 proves the integration/ auto-stamp hook fires;
G2 proves no VM-only marker leaks into the unit tier. G3 proves the e2e/
auto-stamp mirror. G4 proves no catch-all nox session sweeps the bed-hostile
stability tier into a parallel run. G5 proves every chaos-lane module carries
both the `chaos` and `stability` markers. G6 proves the two positive
stability Make legs (and the `repeat` soak, which isn't path-restricted
either) can't co-select the chaos lane. G7 proves the resource-slice legs
(Makefile `M_UNIX`/`M_EMBEDDED` and nox's `tests_unix`/`tests_embedded`) —
which share a resource marker (`integration`/`embedded`) with the chaos lane
and, like the stability legs G6 covers, are bare positive selectors no
catch-all's `not stability` protects — exclude BOTH bed-hostile tiers, not
just one. The G8/G9 families carry the same rules for the BusyBox artifact
tier and the G10/G11 families for the host-contract conformance tier; each of
those states its own reasoning on the test itself.

G11i-G11l are the same family's answer to a hazard the marker cannot see at
all: the conformance tree runs HERMETIC or against the REAL BED depending on
one environment variable, so `-m` reasoning decides which tests a lane
collects and says nothing about what they then reach. Those four are about
the venue knob rather than the marker.
"""

import ast
import contextlib
import re
import shlex
import subprocess
import sys
from itertools import pairwise
from pathlib import Path

import pytest
import yaml
from _pytest.mark.expression import Expression

from scripts.gate_stamp_common import test_roots as pyproject_testpaths
from tests._fixtures.conformance_child import conformance_child_env
from tests._fixtures.make_recipes import expand_macro_calls, macro_definition
from tests._fixtures.paths import CHECKOUT_ROOT, TESTS_ROOT

pytestmark = pytest.mark.interpreter_agnostic

# Runaway guard, not a measurement, for each real child ``--collect-only`` below:
# about 90 s on a quiet machine, 140 s and more on a busy one. It sits several
# times above the busy run, so load never decides the result; a hung child still
# ends here, and the test's own timeout (the guard plus 30 s) is the backstop.
_CHILD_COLLECTION_TIMEOUT_S = 600

_UNIT = TESTS_ROOT / "unit"
_NOXFILE = CHECKOUT_ROOT / "noxfile.py"
_STABILITY_CAMPAIGN = CHECKOUT_ROOT / "scripts" / "stability_campaign.py"

# Markers that mean "needs a VM" — must never appear on a unit-tier test.
_VM_MARKERS = {"integration", "embedded", "hops"}


def test_integration_conftest_autostamps_integration():
    """G1: the integration/ conftest stamps `integration` by directory."""
    from tests.integration import conftest as integ

    integ_root = Path(integ.__file__).parent

    class _FakeItem:
        def __init__(self, path: Path) -> None:
            self.path = path
            self.added: list[str] = []

        def add_marker(self, marker) -> None:
            self.added.append(getattr(marker, "name", str(marker)))

    item = _FakeItem(integ_root / "host" / "test_example.py")
    integ.pytest_collection_modifyitems(config=None, items=[item])
    assert "integration" in item.added


def test_busybox_conftest_autostamps_busybox():
    """G9: the tests/busybox/ conftest stamps `busybox` by directory.

    The stamp is what makes the tier's exclusion from the catch-all lanes
    (G8) a property of the DIRECTORY rather than of each author's memory: a
    new file here that forgot ``@pytest.mark.busybox`` would otherwise ride
    the ordinary CI gates and fetch ~5 MB from busybox.net on every cold
    cache. Same shape as G1 and G3, because it is the same mechanism and its
    silent failure would be just as invisible.
    """
    from tests.busybox import conftest as bb

    bb_root = Path(bb.__file__).parent

    class _FakeItem:
        def __init__(self, path: Path) -> None:
            self.path = path
            self.added: list[str] = []

        def add_marker(self, marker) -> None:
            self.added.append(getattr(marker, "name", str(marker)))

    item = _FakeItem(bb_root / "test_example.py")
    bb.pytest_collection_modifyitems(config=None, items=[item])
    assert "busybox" in item.added

    outsider = _FakeItem(TESTS_ROOT / "unit" / "test_example.py")
    bb.pytest_collection_modifyitems(config=None, items=[outsider])
    assert "busybox" not in outsider.added, (
        "the stamp must be scoped to its own tree — a hook that marks every "
        "item it is handed would deselect the whole suite from the default lanes"
    )


def _decorator_marker_names(node: "ast.FunctionDef | ast.AsyncFunctionDef") -> set[str]:
    """Marker names in one function's decorator list (``@pytest.mark.<name>``).

    Walks each decorator rather than matching its top node, so the called form
    (``@pytest.mark.parametrize(...)``) is seen alongside the plain one.
    """
    names: set[str] = set()
    for decorator in node.decorator_list:
        for sub in ast.walk(decorator):
            if (
                isinstance(sub, ast.Attribute)
                and isinstance(sub.value, ast.Attribute)
                and sub.value.attr == "mark"
            ):
                names.add(sub.attr)
    return names


def test_every_busybox_test_declares_the_marker_it_is_also_stamped_with():
    """G9b: ``tests/busybox/conftest.py`` calls those decorators LOAD-BEARING.

    Nothing enforced it. Deleting all three left the tier at 13 passed, because
    the directory stamp (G9) covers for them — which is exactly the redundancy
    the conftest's own note asks a reader NOT to simplify away, and an
    unenforced "do not" is a comment with a countdown on it.

    The reasons are the conftest's, and each survives only while the decorators
    do: the stamp's effect depends on collection-hook ORDER, which in this repository
    varies with the invocation shape, while a decorator does not; and the stamp
    cannot survive its own file, so deleting or renaming that conftest silently
    returns every test here to the catch-all lanes that fetch from busybox.net.

    Stated over test FUNCTIONS, not modules: a module-level check passes while
    one of three decorators is gone, and one silently-unmarked test in a
    conftest-less future is the whole failure. A module-level ``pytestmark``
    satisfies it too — that is the same declaration written once.
    """
    tier = TESTS_ROOT / "busybox"
    assert tier.is_dir(), "tests/busybox vanished — the G9b decorator guard is scanning nothing"

    seen = 0
    offenders: list[str] = []
    for module in sorted(tier.rglob("test_*.py")):
        tree = ast.parse(module.read_text())
        if "busybox" in _module_pytestmark_names(tree):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("test_"):
                continue
            seen += 1
            if "busybox" not in _decorator_marker_names(node):
                offenders.append(f"{module.relative_to(TESTS_ROOT)}::{node.name}")
    assert seen, "no test function found under tests/busybox (guard misparse?)"
    assert not offenders, (
        f"these tests are stamped `busybox` by tests/busybox/conftest.py but do "
        f"not say so themselves: {offenders}. The stamp depends on collection-hook "
        f"order and cannot survive its own file being renamed; the decorator is "
        f"what still holds in those cases. Add `@pytest.mark.busybox`, or a "
        f"module-level `pytestmark`."
    )


def _module_and_decorator_markers(path: Path) -> set[str]:
    """Marker names referenced by decorators or module-level `pytestmark`."""
    tree = ast.parse(path.read_text())
    found: set[str] = set()
    for node in ast.walk(tree):
        # @pytest.mark.<name>
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Attribute)
            and getattr(node.value, "attr", None) == "mark"
        ):
            found.add(node.attr)
    return found


def test_unit_tier_has_no_vm_markers():
    """G2: no test file under tests/unit/ references a VM-only marker."""
    offenders: list[str] = [
        str(path.relative_to(TESTS_ROOT))
        for path in _UNIT.rglob("test_*.py")
        if _VM_MARKERS & _module_and_decorator_markers(path)
    ]
    assert not offenders, f"VM markers found under tests/unit/: {offenders}"


def _string_constants(tree: ast.Module) -> "dict[str, str]":
    """Name -> value for every ``NAME = "..."`` assignment in *tree*.

    Walks the whole tree rather than only ``tree.body``, so a constant
    assigned inside a function is resolved too; every such name in this
    repository's build files is in fact module-level (``DASHBOARD_MARKER_EXPR``,
    ``PRIMARY_PYTHON``, ``DEEP_PYTHON``).
    """
    return {
        node.targets[0].id: node.value.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    }


def resolve_string(node: ast.expr, constants: "dict[str, str]") -> "str | None":
    """The string *node* spells, or None when this reader cannot tell.

    The one place a build file's string expression is resolved: a ``str``
    constant, a bare name in *constants*, or ``+`` of two such (so a bundle
    string composed from a shared clause constant reads as its literal twin).
    Every reader of ``noxfile.py`` that needs a flag's value goes through it.
    """
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = resolve_string(node.left, constants)
        right = resolve_string(node.right, constants)
        return left + right if left is not None and right is not None else None
    return None


def _template_tokens(template: ast.expr, target: str, values: "list[str]") -> "list[str] | None":
    """*template* (an f-string over *target*, or *target* alone) spelled once per value.

    Anything else an element can be (a call, a format spec, a second name) is not read.
    """
    if isinstance(template, ast.Name) and template.id == target:
        return list(values)
    if not isinstance(template, ast.JoinedStr):
        return None
    pieces: "list[str | None]" = []  # a literal piece, or None for the target
    for piece in template.values:
        if isinstance(piece, ast.Constant) and isinstance(piece.value, str):
            pieces.append(piece.value)
        elif (
            isinstance(piece, ast.FormattedValue)
            and isinstance(piece.value, ast.Name)
            and piece.value.id == target
            and piece.conversion == -1
            and piece.format_spec is None
        ):
            pieces.append(None)
        else:
            return None
    return ["".join(value if piece is None else piece for piece in pieces) for value in values]


def _sequence_tokens(
    node: ast.expr, bundles: "dict[str, list[str]]", constants: "dict[str, str]"
) -> "list[str] | None":
    """The string tokens of a sequence expression, or None when it is not one this reader knows.

    A tuple or list literal; ``tuple(...)``/``list(...)`` of a comprehension (or a bare
    comprehension) with one ``for`` over a known bundle or literal and no ``if``, whose element
    is an f-string over the loop name.
    """
    if isinstance(node, (ast.Tuple, ast.List)):
        return flatten_tokens(node.elts, bundles, constants)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("tuple", "list")
        and len(node.args) == 1
        and not node.keywords
    ):
        return _sequence_tokens(node.args[0], bundles, constants)
    if isinstance(node, (ast.GeneratorExp, ast.ListComp)) and len(node.generators) == 1:
        generator = node.generators[0]
        if generator.ifs or generator.is_async or not isinstance(generator.target, ast.Name):
            return None
        values = (
            bundles.get(generator.iter.id)
            if isinstance(generator.iter, ast.Name)
            else _sequence_tokens(generator.iter, bundles, constants)
        )
        if values is None:
            return None
        return _template_tokens(node.elt, generator.target.id, values)
    return None


def flatten_tokens(
    elements: "list[ast.expr]", bundles: "dict[str, list[str]]", constants: "dict[str, str]"
) -> "list[str]":
    """The string tokens *elements* spell, each ``*sequence`` expanded in place, at any depth.

    A starred bundle name, or a starred sequence expression (:func:`_sequence_tokens`), is
    replaced by its tokens, so a tuple that unpacks another tuple reads as the whole. What
    this reader cannot resolve to a string (``*session.posargs``, a call) is dropped.
    """
    out: "list[str]" = []
    for element in elements:
        if isinstance(element, ast.Starred):
            inner = (
                bundles.get(element.value.id, [])
                if isinstance(element.value, ast.Name)
                else _sequence_tokens(element.value, bundles, constants)
            )
            out += inner or []
        elif (token := resolve_string(element, constants)) is not None:
            out.append(token)
    return out


def _read_bundles(
    statements: "list[ast.stmt]", bundles: "dict[str, list[str]]", constants: "dict[str, str]"
) -> None:
    """Add to *bundles* each sequence assignment of *statements*, in source order."""
    for node in statements:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and (tokens := _sequence_tokens(node.value, bundles, constants)) is not None
        ):
            bundles[node.targets[0].id] = tokens


def _module_level(statements: "list[ast.stmt]") -> "list[ast.stmt]":
    """*statements* in source order, with the bodies of module-level ``if``/``try``/``with``
    spliced in; a function or class body is not entered."""
    found: "list[ast.stmt]" = []
    for node in statements:
        found.append(node)
        if isinstance(node, (ast.If, ast.With)):
            found += _module_level([*node.body, *getattr(node, "orelse", [])])
        elif isinstance(node, ast.Try):
            handlers = [stmt for handler in node.handlers for stmt in handler.body]
            found += _module_level([*node.body, *handlers, *node.orelse, *node.finalbody])
    return found


def sequence_bundles(tree: ast.Module, constants: "dict[str, str]") -> "dict[str, list[str]]":
    """Name -> string tokens of every module-level tuple, list or ``tuple(<comprehension>)``.

    Read in source order, through module-level ``if``/``try``/``with`` blocks and not into a
    function, so a bundle may unpack one defined above it (``*OTHER``); the one reader of the
    noxfile's argument bundles, shared by the invocation scan and the matrix pins. A name
    assigned inside a function is not here: see :func:`local_bundles`.
    """
    bundles: "dict[str, list[str]]" = {}
    _read_bundles(_module_level(tree.body), bundles, constants)
    return bundles


def local_bundles(
    function: ast.FunctionDef, bundles: "dict[str, list[str]]", constants: "dict[str, str]"
) -> "dict[str, list[str]]":
    """*bundles* as *function* sees them: its own assignments over a copy, never the module's.

    Read in ``ast.walk`` order (outer statements before the blocks nested in them), which is
    source order for a function whose assignments are not nested. A local of the same name
    shadows the module bundle inside the function only.
    """
    visible = dict(bundles)
    _read_bundles([n for n in ast.walk(function) if isinstance(n, ast.Assign)], visible, constants)
    return visible


def _python_marker_expressions(source: Path) -> list[str]:
    """Every marker expression passed via ``-m`` anywhere in *source*.

    Scans argument sequences (call args, tuple/list literals — the latter
    catches shared arg bundles like ``HOSTLESS_TEST_ARGS``) for a ``"-m"`` constant and
    takes the string that follows it; a name reference is resolved from
    module-level assignments (``DASHBOARD_MARKER_EXPR``).

    Takes a path rather than reading noxfile.py directly because noxfile.py
    need not be the only Python file that builds pytest lanes. The stability
    campaign driver used to spell its own; it now delegates every tier to make
    or nox, and ``test_the_stability_campaign_spells_no_lane_of_its_own`` keeps
    it that way, because a guard that cannot see a file cannot protect it.
    """
    tree = ast.parse(source.read_text())
    assigns = _string_constants(tree)
    exprs: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            seq = node.args
        elif isinstance(node, (ast.Tuple, ast.List)):
            seq = node.elts
        else:
            continue
        for flag, value in pairwise(seq):
            if not (isinstance(flag, ast.Constant) and flag.value == "-m"):
                continue
            resolved = resolve_string(value, assigns)
            if resolved is not None:
                exprs.append(resolved)
    return exprs


_COMPOSED_SRC = (
    'import nox\nCLAUSES = "not a and not b"\n'
    'LIT = ("tests/unit", "-m", "not a and not b and not serial_timing")\n'
    'COMP = ("tests/unit", "-m", CLAUSES + " and not serial_timing")\n'
    "@nox.session\ndef s(session):\n"
    '    session.run("pytest", *LIT)\n    session.run("pytest", *COMP)\n'
)


def test_the_three_readers_see_a_composed_bundle_as_its_literal_twin(tmp_path):
    # Local: that module imports this one.
    import tests.unit.test_python_matrix_tiering as matrix_tiering

    src = tmp_path / "noxfile.py"
    src.write_text(_COMPOSED_SRC)
    tree = ast.parse(_COMPOSED_SRC)
    assert matrix_tiering._bundles(tree)["COMP"] == matrix_tiering._bundles(tree)["LIT"]
    assert _python_marker_expressions(src).count("not a and not b and not serial_timing") == 2
    inv = _python_pytest_invocations(src, resolve_names=True)
    assert inv[0] == inv[1]
    assert inv[0][:2] == ["pytest", "tests/unit"]


def _nox_marker_expressions() -> list[str]:
    """Every ``-m`` expression in noxfile.py."""
    return _python_marker_expressions(_NOXFILE)


def test_catchall_nox_sessions_exclude_stability():
    """G4: negation-only nox selections must exclude the stability tier.

    The stability tests are bed-HOSTILE by design (e.g. the SIGSTOP-wedge
    test stops test2's sshd listener for tens of seconds), so they may only
    run where they own the bed: the dedicated `make stability-tunnel` lane
    (which selects nothing else, and whose single xdist_group serializes
    them). A catch-all session expression — one built purely from negations,
    which selects *everything else* — sweeps them into a parallel run where
    another worker's concurrent ssh to the wedged host times out (the
    2026-07-19 hop-test failures: 5 of 6 tests_all sessions across two
    checkouts). Expressions with a positive selector (e.g. "browser and not
    soak") can't co-select stability and are exempt.
    """
    catchall = [
        expr
        for expr in _nox_marker_expressions()
        if all(clause.strip().startswith("not ") for clause in expr.split(" and "))
    ]
    assert catchall, "no catch-all -m expressions found in noxfile.py (guard misparse?)"
    offenders = [expr for expr in catchall if "not stability" not in expr]
    assert not offenders, f"catch-all nox marker expressions missing 'not stability': {offenders}"


def _module_pytestmark_names(tree: ast.Module) -> set[str]:
    """Marker names stamped via a module-level ``pytestmark`` assignment.

    Collects both the plain-attribute form (``pytest.mark.chaos``) and the
    called form (``pytest.mark.timeout(300)``, ``pytest.mark.xdist_group(...)``)
    — ``ast.walk`` over the assign node visits a ``Call``'s ``func`` too, so
    both shapes land in the same walk.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets)
        ):
            continue
        for mark in ast.walk(node):
            if (
                isinstance(mark, ast.Attribute)
                and isinstance(mark.value, ast.Attribute)
                and isinstance(mark.value.value, ast.Name)
                and mark.value.value.id == "pytest"
                and mark.value.attr == "mark"
            ):
                names.add(mark.attr)
    return names


def test_chaos_modules_carry_chaos_and_stability():
    """G5: every module under tests/e2e/chaos declares BOTH markers.

    The lane's exclusion from default gates rides entirely on the module-level
    ``stability`` stamp (every catch-all already says ``not stability``); the
    positive ``chaos`` stamp is what the opt-in lane selects. A module missing
    either silently joins gates it must never join, or silently drops out of
    the lane. AST-scan pytestmark like the e2e resource-marker rule does at
    runtime — this guard runs in the no-VM unit gate, so it fires on every PR.
    """
    chaos_dir = TESTS_ROOT / "e2e" / "chaos"
    # Not a skip: the tree has existed since the chaos-hardening work landed,
    # so its absence now means the lane moved and this guard is scanning
    # nothing — the stale "not created yet" skip would hide that forever.
    assert chaos_dir.is_dir(), "tests/e2e/chaos vanished — the G5 marker guard is scanning nothing"
    offenders = []
    for mod in sorted(chaos_dir.glob("test_*.py")):
        tree = ast.parse(mod.read_text())
        marks = _module_pytestmark_names(tree)
        missing = {"chaos", "stability"} - marks
        if missing:
            offenders.append(f"{mod.name}: missing {sorted(missing)}")
    assert not offenders, "chaos modules missing required markers:\n  " + "\n  ".join(offenders)


def test_stability_make_legs_exclude_chaos():
    """G6: the positive stability selectors must not co-select the chaos lane.

    ``stability-unix`` (``stability and integration and not embedded and not
    hops``) and ``stability-embedded`` (``stability and embedded``) would both
    match a double-stamped chaos module; chaos scenarios reboot and blackhole
    the bed, so riding a stability soak would wreck it mid-run. G4 covers
    noxfile catch-alls; this covers the Makefile legs that aren't. ``repeat``
    is included too: unlike the coverage-gated Make legs, it isn't
    path-restricted to tests/unit (it runs the full local suite — unit,
    integration, e2e — under pytest-repeat), so its ``-m`` expression is a
    catch-all in the same sense as noxfile's G4 targets and needs the same
    exclusion.
    """
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    for leg in ("stability-unix", "stability-embedded", "repeat"):
        recipe = makefile.split(f"\n{leg}:", 1)[1].split("\n\n", 1)[0]
        m_exprs = re.findall(r'-m\s+"([^"]+)"', recipe)
        assert m_exprs, f"{leg}: no -m expression found (recipe reshaped? update G6)"
        offenders = [e for e in m_exprs if "not chaos" not in e]
        assert not offenders, f"{leg}: -m expressions missing 'not chaos': {offenders}"


def test_resource_slice_legs_exclude_stability_and_chaos():
    """G7: the resource-slice legs must exclude BOTH bed-hostile tiers.

    ``M_UNIX`` (Makefile, backing ``coverage-unix`` / nox's ``tests_unix``)
    and ``M_EMBEDDED`` (backing ``coverage-embedded`` / ``tests_embedded``)
    are bare positive selectors on the same resource marker
    (``integration``/``embedded``) the chaos lane's modules are also stamped
    with — no catch-all's ``not stability`` (G4) protects them, the same gap
    G6 closed for the stability legs. Without ``not stability and not chaos``
    on both, a resource-slice run co-selects chaos scenarios that soft-reboot
    the leased host and blackhole SSH mid-suite. Covers the Makefile vars
    directly (parsed like G6's recipe scrape) and the two nox sessions (via
    G4's ``_nox_marker_expressions()`` scraper) — both hand-editable
    surfaces, so both need their own pin.
    """
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    for var in ("M_UNIX", "M_EMBEDDED"):
        m = re.search(rf"^{var} := (.+)$", makefile, re.MULTILINE)
        assert m, f"{var} definition not found in Makefile (reshaped? update G7)"
        expr = m.group(1)
        missing = [clause for clause in ("not stability", "not chaos") if clause not in expr]
        assert not missing, f"{var} missing {missing}: {expr!r}"

    # Distinguish tests_unix's and tests_embedded's expressions from the
    # other -m expressions in noxfile.py (several share the substrings
    # "integration"/"embedded") by their leading clause: tests_unix's starts
    # with a bare positive "integration", tests_embedded's is bare
    # "embedded" (as opposed to e.g. chaos_embedded's "chaos and embedded",
    # whose leading clause is "chaos").
    exprs = _nox_marker_expressions()
    unix_exprs = [e for e in exprs if e.split(" and ")[0].strip() == "integration"]
    embedded_exprs = [e for e in exprs if e.split(" and ")[0].strip() == "embedded"]
    assert unix_exprs, "no nox -m expr led by 'integration' (tests_unix reshaped? update G7)"
    assert embedded_exprs, "no nox -m expr led by 'embedded' (tests_embedded reshaped? update G7)"
    for label, found in (("tests_unix", unix_exprs), ("tests_embedded", embedded_exprs)):
        for expr in found:
            missing = [clause for clause in ("not stability", "not chaos") if clause not in expr]
            assert not missing, f"{label} -m expression missing {missing}: {expr!r}"


def _makefile_marker_variables(text: str) -> "dict[str, str]":
    """The ``M_* := ...`` marker-expression variables the Makefile's lanes share, expanded.

    A variable may name an earlier one (``M_COVERAGE_BED`` is built on
    ``M_COVERAGE``); its value is returned with that reference expanded, as
    make's ``:=`` expands it, so a single pass of
    :func:`_expand_makefile_variables` resolves any leg.
    """
    variables: "dict[str, str]" = {}
    for name, value in re.findall(r"^(M_[A-Z_]+) := (.+)$", text, re.MULTILINE):
        variables[name] = _expand_makefile_variables(value, variables)
    return variables


def _expand_makefile_variables(expr: str, variables: "dict[str, str]") -> str:
    """*expr* with every ``$(M_*)`` reference replaced by its definition."""
    for name, value in variables.items():
        expr = expr.replace(f"$({name})", value)
    return expr


def _makefile_marker_expressions(text: str) -> list[str]:
    """Every pytest ``-m`` expression in the Makefile, with ``M_*`` variables expanded.

    Read from :func:`_makefile_pytest_invocations`, the one reader of the Makefile's
    pytest argv (it joins backslash continuations, the soak lanes' shape, and drops
    comment lines: the marker-policy prose above ``M_UNIX`` quotes real expressions).
    Only a pytest invocation's ``-m`` counts: the release's ``git commit -m
    "chore(matrix): …"`` lines carry a ``-m`` too, and a message is not a marker
    expression.
    """
    variables = _makefile_marker_variables(text)
    return [
        _expand_makefile_variables(value, variables)
        for argv in _makefile_pytest_invocations(text)
        for flag, value in pairwise(argv[argv.index("pytest") :])
        if flag == "-m"
    ]


def test_makefile_marker_expressions_read_continued_pytest_lines_and_no_commit_message():
    makefile = (
        "M_X := not stability\n"
        "a:\n"
        "\t@uv run pytest \\\n"
        '\t  -m "$(M_X) and not serial_timing" tests/unit\n'
        "b:\n"
        '\t@git commit -q -m "chore(matrix): re-measure" && uv run pytest -m "$(M_X)"\n'
        "c:\n"
        '\t@$(SAY) "pytest: -m is in a message here"\n'
    )
    assert _makefile_marker_expressions(makefile) == [
        "not stability and not serial_timing",
        "not stability",
    ]


def _catchall(exprs: "list[str]") -> list[str]:
    """The expressions built purely from negations — they select everything else."""
    return [e for e in exprs if all(c.strip().startswith("not ") for c in e.split(" and "))]


def test_catchall_lanes_exclude_busybox():
    """G8: no default lane may fetch from busybox.net.

    The `busybox` tier downloads ~5 MB of real artifacts from busybox.net and
    RAISES rather than skipping when it cannot get them (that refusal is
    deliberate — see tests/_fixtures/busybox.py — because a silent skip is how
    the tier's coverage would evaporate unnoticed). Both halves of that are
    fine in a dedicated lane and wrong in a default one: left selected, an
    upstream outage reds the ordinary CI gate, and every cold-cache run pays
    the download.

    An all-negation expression selects everything else and so needs the clause
    spelled out — same rule and same reasoning as G4's `not stability`,
    applied to both build files because both hand-edit their own lanes.

    This guard once also argued that positive selectors need no exclusion
    "by construction", because the marked tests carried no other resource
    marker. That stopped being true when Tier 1 landed under
    tests/integration/ and was auto-stamped `integration`. The claim now
    belongs to G8d, which derives what each lane can select instead of
    reasoning about the shape of its expression; this guard keeps only the
    catch-all half, whose message names the failure precisely.
    """
    makefile = _makefile_marker_expressions((CHECKOUT_ROOT / "Makefile").read_text())
    nox = _nox_marker_expressions()
    for label, exprs in (("Makefile", makefile), ("noxfile.py", nox)):
        catchall = _catchall(exprs)
        assert catchall, f"no catch-all -m expressions found in {label} (guard misparse?)"
        offenders = [e for e in catchall if "not busybox" not in e]
        assert not offenders, (
            f"{label} catch-all lanes missing 'not busybox' — each would fetch "
            f"real artifacts from busybox.net on every cold cache: {offenders}"
        )


def test_the_busybox_tier_still_has_a_lane():
    """G8b: excluding a tier everywhere and running it nowhere is not a fix.

    G8 removes `busybox` from every default lane, which on its own would
    delete the tier's coverage while every gate stayed green — the exact
    failure the fixture's raise-don't-skip rule exists to prevent, arrived at
    from the other side. Pin the opt-in lane that G8 presupposes.
    """
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    positive = [e for e in _makefile_marker_expressions(makefile) if "busybox" in e.split(" and ")]
    assert positive, (
        "no Makefile lane positively selects `-m busybox`, so the tier G8 "
        "excludes from every default lane now runs nowhere"
    )


def _autostamped_markers() -> "dict[str, list[Path]]":
    """Marker -> EVERY directory whose conftest stamps it on the items below.

    Derived from the conftests instead of listed here, so a tier that starts
    auto-stamping is covered the day it lands rather than the day someone
    remembers this guard exists.

    A list per marker, not one directory. The single-directory version was
    wrong in the direction that hides things: with `dict[str, Path]` only the
    last-sorted conftest survived, so a SECOND directory stamping the same
    marker evicted the first and both G8d and G8e went quiet about it — a
    stamped-only tier outside `testpaths` passed both. That is not
    hypothetical: a second `tests/busybox/*/conftest.py` was planned while the
    artifact tier still had sub-tiers, and adding it would have evicted
    `tests/busybox`, leaving the current tier
    visible to these guards only because every module still happens to type
    `@pytest.mark.busybox`.
    """
    stamped: "dict[str, list[Path]]" = {}
    for conftest in sorted(TESTS_ROOT.rglob("conftest.py")):
        for marker in re.findall(r'item\.add_marker\(\s*"(\w+)"\s*\)', conftest.read_text()):
            stamped.setdefault(marker, []).append(conftest.parent)
    return stamped


_CARRIED_BESIDE = {"kmodcov_stability": {"kmodcov"}, "kmodcov_chaos": {"kmodcov"}}
"""Marks a module never carries alone, with the mark beside them; tests/unit/test_kmodcov_lanes.py
reads both lane modules' marks and holds them to it."""


def _marker_sets_of_modules_carrying(marker: str) -> "list[set[str]]":
    """Every distinct marker set a *marker*-carrying module ends up with.

    A module's markers are what it writes plus what its location stamps on it,
    and BOTH halves decide membership here: a module counts as carrying
    *marker* when it says so in its own text OR when a conftest above it
    stamps that marker by directory. Text alone was not enough — the tier this
    guard exists for is now stamped by ``tests/busybox/conftest.py``, so a file
    there that never types the marker still runs in the lane, and a guard that
    could not see it would go quiet exactly when the stamp did its job.

    Kept as separate sets rather than unioned, because a union would credit
    every location with every other location's markers and report lanes that
    cannot in fact reach the tier: ``tests/unit/host/`` stamps nothing, while
    ``tests/busybox/`` stamps ``busybox``.
    """
    stamped = _autostamped_markers()
    assert stamped, "no conftest stamps a marker by directory (guard misparse?)"
    needle = f"pytest.mark.{marker}"
    sets = []
    for module in sorted(TESTS_ROOT.rglob("test_*.py")):
        inherited = {
            name for name, roots in stamped.items() if any(root in module.parents for root in roots)
        }
        if marker not in inherited and needle not in module.read_text():
            continue
        sets.append({marker} | inherited | _CARRIED_BESIDE.get(marker, set()))
    assert sets, f"nothing carries the {marker} marker (tier deleted? guard misparse?)"
    return sets


def _marker_matcher(markers: "frozenset[str] | set[str]"):
    """A pytest ``ExpressionMatcher`` over one collected item's marker names.

    Refuses the ``marker(kwarg=...)`` expression form loudly instead of
    guessing: no lane spells one today, and a gate that quietly answered
    "matches nothing" for a shape it does not model would report a live leg
    as empty (or, worse for the next reader, be believed).
    """

    def matches(name: str, /, **kwargs: object) -> bool:
        if kwargs:
            raise pytest.UsageError(
                f"marker expression uses the kwargs form `{name}(...)`, which this "
                "gate does not model — teach it the form rather than dropping the leg"
            )
        return name in markers

    return matches


def _can_select(expr: str, markers: "set[str]") -> bool:
    """Whether the ``-m`` expression *expr* selects a test carrying *markers*.

    Evaluated by pytest's own expression compiler, so every shape a lane can
    spell is read as pytest reads it — a parenthesised disjunction included
    (``coverage-bed``'s ``(integration or embedded)``, #797), which a reader
    that split on ``and`` took for a positive marker no item carries.
    """
    return Expression.compile(expr).evaluate(_marker_matcher(markers))


def _lanes_reaching_tier_unasked(marker: str) -> "list[str]":
    """The `-m` expressions that can select a module carrying *marker* without naming it.

    Stated over what a lane can SELECT, not over the shape of its expression: a
    positive resource selector (`integration`, `embedded`) reaches a tier whose
    modules carry that resource marker too, and a negation-only check would miss it.
    """
    tier = _marker_sets_of_modules_carrying(marker)
    assert tier, f"no module carries the {marker} marker (tier deleted? guard misparse?)"
    surfaces = (
        ("Makefile", _makefile_marker_expressions((CHECKOUT_ROOT / "Makefile").read_text())),
        ("noxfile.py", _nox_marker_expressions()),
    )
    offenders = []
    for label, exprs in surfaces:
        assert exprs, f"no -m expressions found in {label} (guard misparse?)"
        for expr in exprs:
            if marker in {term.strip() for term in expr.split(" and ")}:
                continue
            if any(_can_select(expr, markers) for markers in tier):
                offenders.append(f"{label}: {expr!r}")
    return offenders


def test_a_line_that_runs_pytest_twice_is_read_as_two_invocations() -> None:
    recipe = (
        "lane:\n"
        '\t@export A=1; \\\n\t  timeout 5 uv run pytest tests/a -m "x"; \\\n\t  one=$$?; \\\n'
        '\t  B=2 uv run pytest tests/b -m "y" || true; rc=$$one\n'
    )
    first, second = _makefile_pytest_invocations(recipe)
    assert (first[0], first[-1]) == ("@export", "one=$$?;")
    assert "tests/a" in first
    assert "tests/b" not in first
    assert second[:4] == ["B=2", "uv", "run", "pytest"]
    assert "tests/b" in second
    assert "tests/a" not in second


def test_can_select_reads_a_grouped_disjunction_as_pytest_does() -> None:
    assert _can_select("(integration or embedded) and not busybox", {"embedded"})
    assert not _can_select("(integration or embedded) and not busybox", {"embedded", "busybox"})
    assert not _can_select("(integration or embedded) and not busybox", {"unit"})
    assert _can_select("not busybox and not conformance", {"integration"})
    assert not _can_select("busybox and not conformance", {"integration"})


def test_no_lane_but_the_busybox_lane_can_select_the_busybox_tier():
    """G8d: G8's premise is only true while the tier stays where it is.

    G8 excludes `busybox` from the catch-alls and argued the positive
    selectors need no exclusion "by construction", because the marked tests
    carry no other resource marker. Tier 1 falsified that for one commit: it
    was first written to ``tests/integration/busybox/``, where the integration
    conftest's auto-stamp (G1) added ``integration`` to all fifteen of its
    tests, and ``M_UNIX`` / nox's ``tests_unix`` — bare positive selectors on
    ``integration``, which no catch-all's exclusion protects — began selecting
    them. Measured, not predicted: a ``--collect-only`` under M_UNIX's
    expression returned all five of Tier 1's parametrisations, putting a ~5 MB
    busybox.net fetch, and a fixture that RAISES rather than skips when
    upstream is down, inside the bed lane.

    The tier moved to ``tests/busybox/`` and the premise became true again, so
    no lane carries a `not busybox` clause on its account today. That is
    exactly why this guard is worth keeping and why it is written the way it
    is: the fix was a FILE MOVE, which nothing in a marker expression records,
    and the next tier dropped under an auto-stamping directory would reopen
    the hole silently. The rule is therefore stated over what a lane can
    actually SELECT rather than over the shape of its expression — a lane
    reaches the tier when every positive term is a marker the tier carries and
    no negated term is. That subsumes G8's catch-all rule (positives are empty
    there, so only the negation answers), spares lanes that merely look
    dangerous (``stability and integration and ...`` cannot reach a tier
    carrying no ``stability``), and re-derives its premise on every run
    instead of remembering it.
    """
    offenders = _lanes_reaching_tier_unasked("busybox")
    assert not offenders, (
        f"these lanes reach the BusyBox tier without asking for it, so each "
        f"fetches real artifacts over the network and fails hard when upstream "
        f"is down: {offenders}. Add `not busybox`, or move the tier out of a "
        f"directory whose conftest stamps a marker they select."
    )


def _directories_carrying(marker: str) -> "set[Path]":
    """Directories holding a test module that ends up *marker*-marked."""
    stamped = _autostamped_markers()
    needle = f"pytest.mark.{marker}"
    return {
        module.parent
        for module in TESTS_ROOT.rglob("test_*.py")
        if needle in module.read_text()
        or any(root in module.parents for root in stamped.get(marker, []))
    }


def test_the_busybox_tier_is_visible_to_a_pathless_run():
    """G8e: a tier absent from `testpaths` is deleted from CI, silently and green.

    `make busybox` is `pytest -m busybox` with NO path argument, and a
    path-less invocation collects `testpaths` and nothing else. So a tier
    directory that is not under one of those roots is not merely deselected —
    it is never collected, the lane reports a smaller number, and every gate
    stays green. Measured while moving Tier 1 out of tests/integration/: with
    `tests/busybox` missing from `testpaths`, `make busybox` collected and
    passed FIVE tests instead of twenty, and nothing anywhere said so.

    G8b and G8c pin that the lane exists and that CI invokes it. Neither can
    see this, because both reason about the lane rather than about what the
    lane can reach. Derived from where the marked modules actually live, so a
    directory that starts carrying marked modules is covered the day it lands.
    """
    roots = [CHECKOUT_ROOT / p for p in pyproject_testpaths(CHECKOUT_ROOT)]
    assert roots, "no testpaths in pyproject.toml (guard misparse?)"

    directories = _directories_carrying("busybox")
    assert directories, "no directory holds a busybox-marked module (guard misparse?)"
    invisible = sorted(
        str(d.relative_to(CHECKOUT_ROOT))
        for d in directories
        if not any(root == d or root in d.parents for root in roots)
    )
    assert not invisible, (
        f"{invisible} hold busybox-marked tests but lie outside `testpaths`, so a "
        f"path-less `pytest -m busybox` never collects them — the lane would pass "
        f"while running a subset of the tier it names"
    )


# Options that take their value as the NEXT argv token, so that token is not a
# path however much it looks like one. Only `-m`-less invocations are scanned
# below, and for those the direction of a miss matters: an unlisted
# value-taking option whose value happens to exist on disk (`--output
# reports/playwright`) would turn a PATH-LESS invocation — which collects all
# of `testpaths`, the widest reach there is — into one that looks scoped to a
# harmless directory. That is the one error that hides an offender, so the
# list is of every such option this repository's lanes actually pass.
_VALUE_FLAGS = frozenset(
    {
        "-c",
        "-k",
        "-m",
        "-n",
        "-o",
        "-p",
        "--browser",
        "--cov-report",
        "--count",
        "--deselect",
        "--ignore",
        "--junitxml",
        "--output",
        "--repeat-scope",
    }
)


def _branch_for(
    python: str, stmts: "list[ast.stmt]", constants: "dict[str, str]"
) -> "list[ast.stmt]":
    """*stmts* with every ``if session.python == …`` ladder resolved for *python*.

    Only a TOP-LEVEL ``if`` is resolved, and only the ladder shape; any other
    top-level ``if`` is refused (``if session.posargs:`` included — the reader
    cannot tell which branch a run takes, so it reads neither). A ladder
    nested inside a compound statement survives this pass with both branches
    readable; :func:`_python_pytest_invocations` refuses that afterwards.
    """
    chosen: "list[ast.stmt]" = []
    for stmt in stmts:
        if not isinstance(stmt, ast.If):
            chosen.append(stmt)
            continue
        test = stmt.test
        readable = (
            isinstance(test, ast.Compare)
            and isinstance(test.left, ast.Attribute)
            and test.left.attr == "python"
            and len(test.ops) == 1
            and isinstance(test.ops[0], ast.Eq)
            and isinstance(test.comparators[0], (ast.Name, ast.Constant))
        )
        assert readable, (
            f"line {stmt.lineno}: an `if` this reader cannot resolve — only a top-level "
            f"`if session.python == <str constant or name>` ladder is read"
        )
        value = resolve_string(test.comparators[0], constants)
        assert value is not None, (
            f"line {stmt.lineno}: `session.python` is compared with "
            f"{ast.unparse(test.comparators[0])}, not a str"
        )
        chosen += _branch_for(python, stmt.body if value == python else stmt.orelse, constants)
    return chosen


def _mentions_python(node: ast.AST) -> bool:
    """Whether *node* reads a ``.python`` attribute anywhere (``session.python``)."""
    return any(isinstance(sub, ast.Attribute) and sub.attr == "python" for sub in ast.walk(node))


def _python_pytest_invocations(
    source: Path,
    *,
    resolve_names: bool = False,
    scope: "str | None" = None,
    python: "str | None" = None,
) -> "list[list[str]]":
    """Every ``pytest`` argv built in *source*, each kept whole as its literal tokens.

    The reading is :func:`_python_calls`'s (its arguments mean the same here); this keeps the
    argvs that run ``pytest``, in the order the walk finds them.
    """
    calls = _python_calls(source, resolve_names=resolve_names, scope=scope, python=python)
    return [tokens for _, tokens in calls if "pytest" in tokens]


def _python_calls(
    source: Path,
    *,
    resolve_names: bool = False,
    scope: "str | None" = None,
    python: "str | None" = None,
) -> "list[tuple[ast.AST, list[str]]]":
    """Every call and sequence literal built in *source*, each with its literal tokens.

    THE ONE READER of the noxfile's commands: :func:`_python_pytest_invocations` keeps the
    ones that run ``pytest``, and a reader that needs the order of a session's commands
    (the lane guard's walker) sorts these nodes by position. What follows says how an argv is
    read.

    A second pass over the same syntax :func:`_python_marker_expressions`
    walks, deliberately not an extension of it. That helper answers "which
    marker expressions exist here", and a list of expressions cannot
    distinguish a lane that HAS no ``-m`` from a lane the scanner never saw —
    which is precisely the distinction G8f is about. Keeping each invocation
    whole makes the ABSENCE of a flag readable.

    ``*BUNDLE`` arguments are expanded from tuple/list assignments
    (``HOSTLESS_TEST_ARGS``), a bundle that unpacks another bundle and a
    ``tuple(f"--ignore={d}" for d in OTHER)`` over one included
    (:func:`sequence_bundles`). Non-literal arguments are dropped
    (``_junitxml(session, ...)``, ``*session.posargs``, and by default
    ``DASHBOARD_MARKER_EXPR``); every way that can be wrong is wrong in the
    loud direction FOR G8f — a dropped path makes an invocation look path-less
    and so WIDER, and a dropped ``-m`` puts it in front of that guard rather
    than past it.

    ``resolve_names=True`` additionally substitutes string constants for their
    bare-name references (:func:`_string_constants`). Off by default because
    dropping them is the safe direction for G8f's presence question, and ON
    for the caller that needs a flag's VALUE and not just its presence: the
    lane-leg membership gate in ``tests/unit/test_lane_invariants.py``, where
    a dropped ``DASHBOARD_MARKER_EXPR`` leaves ``-m`` adjacent to
    ``"--browser"`` and the next token would be read as the marker expression.

    *scope* names one top-level function (a nox session) and only calls
    inside it are read, with the module's bundles and constants still in
    force. With *python* as well, an ``if session.python == X`` / ``elif`` /
    ``else`` ladder inside it is RESOLVED for that interpreter (X a module
    string constant or a literal) and only the branch it runs is read; any
    other test shape on ``session.python`` is refused loudly. The release
    census reads one (session, interpreter) at a time.
    """
    tree = ast.parse(source.read_text())
    constants = _string_constants(tree) if resolve_names else {}
    bundles = sequence_bundles(tree, constants)
    root: "ast.AST" = tree
    # (a subtree, the bundles it sees): a function's own assignments are visible in it only
    views: "list[tuple[ast.AST, dict[str, list[str]]]]" = [
        (
            node,
            local_bundles(node, bundles, constants)
            if isinstance(node, ast.FunctionDef)
            else bundles,
        )
        for node in tree.body
    ]
    if scope is not None:
        matches = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == scope]
        assert matches, f"{source.name} has no top-level function {scope!r}"
        root = matches[0]
        views = [(root, local_bundles(matches[0], bundles, constants))]
        if python is not None:
            root = ast.Module(
                body=_branch_for(python, root.body, _string_constants(tree)), type_ignores=[]
            )
        # A ladder the top-level pass did not reach (nested in `with`, `for`,
        # `try`; an `IfExp`; a `match`) — or ANY ladder when no *python* was
        # given to resolve it for — would be walked with BOTH branches
        # readable, crediting a run with legs it never executes.
        unresolved = [
            node.lineno
            for node in ast.walk(root)
            if (isinstance(node, (ast.If, ast.IfExp)) and _mentions_python(node.test))
            or (isinstance(node, ast.Match) and _mentions_python(node.subject))
        ]
        assert not unresolved, (
            f"{source.name}: {scope} tests session.python at line(s) {unresolved} in a "
            f"shape this reader cannot resolve — only a top-level `if`/`elif`/`else` "
            f"ladder is read, and only for a run that names its interpreter"
        )
    if scope is not None and python is not None:
        views = [(root, views[0][1])]  # the ladder resolved for *python*, not the whole function
    found: "list[tuple[ast.AST, list[str]]]" = []
    for subtree, visible in views:
        for node in ast.walk(subtree):
            if isinstance(node, ast.Call):
                seq = list(node.args)
            elif isinstance(node, (ast.Tuple, ast.List)):
                seq = list(node.elts)
            else:
                continue
            found.append((node, flatten_tokens(seq, visible, constants)))
    return found


def _makefile_pytest_invocations(text: str) -> "list[list[str]]":
    """Every ``pytest`` argv in the Makefile's recipes, each kept whole.

    Backslash continuations are joined first — the soak lanes spell one
    invocation across six lines — and comment lines dropped, for the same
    reason :func:`_makefile_marker_expressions` drops them: the marker-policy
    prose quotes real invocations, and a scanner that reads documentation as
    configuration fails on the wrong thing.
    """
    lines: "list[str]" = []
    pending = ""
    for raw in expand_macro_calls(text).splitlines():
        if raw.strip().startswith("#"):
            continue
        stripped = raw.rstrip()
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        lines.append(pending + raw)
        pending = ""

    found: "list[list[str]]" = []
    for line in lines:
        if not re.search(r"\bpytest\b", line):
            continue
        try:
            tokens = shlex.split(line)
        except ValueError:  # pragma: no cover - unbalanced quotes would be a Make error too
            continue
        if "pytest" in tokens:
            found.extend(_one_pytest_each(tokens))
    return found


def _one_pytest_each(tokens: "list[str]") -> "list[list[str]]":
    """*tokens* of one shell line, cut so that each part runs ``pytest`` once.

    A lane that keeps going after a red leg runs both legs in one line, each status
    kept in a variable. The cut falls after the last shell operator before each later
    ``pytest``, so what stands before the first one stays with it.
    """
    parts: "list[list[str]]" = []
    start = operator = 0
    seen = False
    for index, token in enumerate(tokens):
        if token == "pytest":
            if seen and operator > start:
                parts.append(tokens[start:operator])
                start = operator
            seen = True
        elif token in _SHELL_OPERATORS or token.endswith(";"):
            operator = index + 1
    return [*parts, tokens[start:]]


# Where a recipe line's pytest argv ends: a shell list or redirection operator. What follows
# (`|| { [ $$? -eq 5 ] ...}`, `; $(MAKE) ...`) is another command, never one of its roots.
_SHELL_OPERATORS = frozenset({"||", "&&", "|", ";", ">", ">>"})
# A make function call's first token (`$(call`, `$(foreach`): shlex splits the call at its
# spaces, so the reader skips tokens until the call's parentheses balance.
_MAKE_FUNCTION = re.compile(r"\$\([a-z]+")
# What an unexpanded reference looks like inside a token: `$(X)`, `${X}`, a shell `$$X`.
_UNEXPANDED = ("$(", "${", "$$")


def _pytest_argv(tokens: "list[str]") -> "list[str]":
    """The tokens after `pytest`, up to the first shell operator (a trailing `;` included)."""
    argv: "list[str]" = []
    for token in tokens[tokens.index("pytest") + 1 :]:
        if token in _SHELL_OPERATORS:
            break
        if token.endswith(";"):
            argv.append(token[:-1])
            break
        argv.append(token)
    return argv


def _selected_roots(tokens: "list[str]") -> "list[Path]":
    """The paths an invocation restricts collection to; empty means path-less.

    A positional token holding `$(`, `${` or `$$` refuses (a make function call such as
    `$(call junitxml,x)` is skipped whole): dropped as a path that does not exist, it would make the
    leg read as path-less — every item under testpaths — which is how a recipe whose roots
    come from the command line (`$(PATHS)`) once passed the nonempty-leg pin as a lane over
    `<testpaths>`. A caller that knows such a variable substitutes it first.
    """
    roots: "list[Path]" = []
    rest = _pytest_argv(tokens)
    skip = False
    depth = 0  # open parentheses of a make function call being skipped
    for token in rest:
        if depth or _MAKE_FUNCTION.fullmatch(token):
            depth += token.count("(") - token.count(")")
            continue
        if skip:
            skip = False
            continue
        if token in _VALUE_FLAGS:
            skip = True
            continue
        if token.startswith("-"):
            continue
        assert not any(marker in token for marker in _UNEXPANDED), (
            f"`{token}` holds an unexpanded variable where a path goes in "
            f"`{' '.join(tokens)}` — substitute it before reading the roots"
        )
        candidate = CHECKOUT_ROOT / token
        if candidate.exists():
            roots.append(candidate)
    return roots


def _modules_carrying(marker: str) -> "set[Path]":
    """Test modules that end up *marker*-marked — by their own decorators or a stamp.

    The module's own half is decided by AST (``_module_and_decorator_markers``)
    and not by a text needle. ``_directories_carrying``, which G8e uses, greps
    for the string and therefore counts THIS file, whose only mentions of
    ``pytest.mark.busybox`` are in prose. Harmless there — G8e asks whether a
    directory sits inside ``testpaths`` and ``tests/unit`` does — and not
    harmless here, where the same false positive would condemn every
    path-selected lane that touches ``tests/unit`` for a docstring. The text
    scan in G8d/G8e — and in their G11d/G11e analogues, which since this file
    grew conformance prose count ``tests/unit`` as a conformance-carrying
    directory for exactly that reason — is recorded debt; it is not inherited.
    """
    stamped = _autostamped_markers().get(marker, [])
    needle = f"pytest.mark.{marker}"
    found: "set[Path]" = set()
    for module in TESTS_ROOT.rglob("test_*.py"):
        # Short-circuit order matters for cost, not correctness: this walks
        # every test module in the tree, and the text needle gates the parse so
        # only the handful that mention the marker are read as syntax.
        if any(root in module.parents for root in stamped) or (
            needle in module.read_text() and marker in _module_and_decorator_markers(module)
        ):
            found.add(module)
    return found


def test_a_lane_that_selects_by_path_cannot_reach_the_busybox_tier():
    """G8f: G8, G8b, G8c, G8d and G8e all reason over ``-m``. A lane need not have one.

    ``tests_unit_repeat`` did not. It ran ``pytest tests/unit`` with no marker
    expression at all, selecting purely by PATH, and
    ``tests/unit/host/test_busybox_artifacts.py`` holds the tier's five
    network-fetching parametrisations. So a job on every push and every PR — a
    member of ``report-failure``'s ``needs`` — downloaded ~5 MB from
    busybox.net on every cold cache and would have gone red on an upstream
    outage. Measured, not predicted: the lane's exact invocation against an
    empty ``OTTO_BUSYBOX_CACHE`` reported ``10 passed`` and left all five
    artifacts in the cache.

    None of the five guards above could see it, and not one of them was
    written badly: each derives what a MARKER EXPRESSION can select, and an
    invocation with no marker expression is outside that domain by
    construction. This one is stated over the complementary half — what a
    lane's PATHS can reach when nothing deselects anything — so the family
    covers both ways a lane can pick tests. A path-less invocation is the
    widest case of all, not the narrowest: it collects ``testpaths``, which is
    where the tier deliberately lives (G8e).

    The rule is deliberately about reach rather than about the fix: adding
    ``-m "not busybox"`` satisfies it, and so does moving the marked modules
    out of every path such a lane names.

    SURFACE BOUND, stated here because a guard that reads as complete is how
    the next offender gets in. This parses ``Makefile`` and ``noxfile.py``
    (``scripts/stability_campaign.py`` delegates to them, pinned by
    ``test_the_stability_campaign_spells_no_lane_of_its_own``). It does NOT see a raw ``pytest``
    written directly into a GitHub workflow step, and two such invocations
    are live right now — the ``chaos-tier2`` and ``chaos-docker`` jobs in
    ``.github/workflows/nightly.yml``, which run ``pytest`` on a path
    directly rather than through a make target. Named by job rather than by
    line, because the line moved the first time anything was inserted above
    them. Neither reaches this tier today, which is why the tree is
    compliant, but they are the shape this guard cannot judge, not a
    hypothetical one. It
    also misses a ``pytest`` buried inside ``bash -c "..."``, which shlex
    hands over as a single token; a ``$(VAR)``-supplied pytest IS caught.
    Widening the surface to the workflows is the obvious next step if a
    marked tier ever needs to run there.
    """
    testpaths = [CHECKOUT_ROOT / p for p in pyproject_testpaths(CHECKOUT_ROOT)]
    assert testpaths, "no testpaths in pyproject.toml (guard misparse?)"

    carrying = _modules_carrying("busybox")
    assert carrying, "no module carries the busybox marker (tier deleted? guard misparse?)"

    surfaces = (
        ("Makefile", _makefile_pytest_invocations((CHECKOUT_ROOT / "Makefile").read_text())),
        ("noxfile.py", _python_pytest_invocations(_NOXFILE)),
    )
    markerless: "list[tuple[str, list[str]]]" = []
    for label, invocations in surfaces:
        assert invocations, f"no pytest invocation found in {label} (guard misparse?)"
        # A ``--collect-only`` lane imports every module it names and executes
        # none: the tier's side effects — the artifact download here, the
        # throwaway sshd in G11f — live in test bodies and fixtures, which
        # collection never reaches. ``collect-check`` is such a lane on purpose
        # (a forgotten ``git add`` of a marked module is exactly what it exists
        # to catch), so it is exempt from a rule about what a lane RUNS.
        markerless += [
            (label, tokens)
            for tokens in invocations
            if "-m" not in tokens and "--collect-only" not in tokens
        ]
    # Without this the guard is green whenever the scanners break, which is the
    # one failure mode a scanner-based rule really has. Two `-m`-less lanes
    # exist today after the collect-only exemption (both `pytest ... src/otto`
    # doctest runs), so an empty result
    # means the parse stopped seeing invocations, not that the repository stopped
    # having them.
    assert markerless, (
        "no `-m`-less pytest invocation found in any surface (guard misparse?) — "
        "this rule is about the lanes marker reasoning cannot see, so with none "
        "of them in view it proves nothing"
    )

    offenders: "list[str]" = []
    for label, tokens in markerless:
        roots = _selected_roots(tokens) or testpaths
        reached = sorted(
            {
                str(module.relative_to(CHECKOUT_ROOT))
                for module in carrying
                for root in roots
                if root == module or root in module.parents
            }
        )
        if reached:
            argv = " ".join(tokens[tokens.index("pytest") :])
            offenders.append(f"{label}: `{argv}` reaches {reached}")
    assert not offenders, (
        f"these lanes pick their tests by PATH with no `-m` expression, so "
        f"nothing deselects the BusyBox tier: each one downloads ~5 MB of real "
        f"artifacts on a cold cache and fails hard when upstream is down. "
        f'{offenders}. Add `-m "not busybox"`, or move the marked modules out '
        f"of the paths the lane names."
    )


def _makefile_recipes() -> "dict[str, str]":
    """Target name -> its recipe text, for every Makefile target with a recipe."""
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    blocks = re.finditer(r"^([a-zA-Z0-9_.-]+):[^\n]*\n((?:\t[^\n]*\n)+)", makefile, re.MULTILINE)
    return {block.group(1): block.group(2) for block in blocks}


def _makefile_targets_selecting(marker: str) -> "list[str]":
    """Names of the Makefile targets whose recipe positively selects *marker*.

    Derived from the recipe text rather than hardcoded, so renaming the lane
    moves the guard with it instead of quietly leaving it pinned to a target
    that no longer exists.

    Positive membership is decided TERM BY TERM -- the same reading G8b and
    G11b already use on the same expressions -- and not by matching the whole
    `-m "..."` string. The whole-string form was here first and was wrong in
    the direction that hides a lane: it recognised `-m "conformance"` and
    stopped recognising the SAME lane the moment it was refined to
    `-m "conformance and not conformance_bed"`, which made G11c report that no
    Makefile target selected the tier at all while the target sat unchanged
    two lines above its own recipe. Measured -- that is exactly how this
    widening was found.

    Deliberately does NOT expand `$(M_*)` references the way
    `_makefile_marker_expressions` does. A lane that selects a tier through a
    shared variable is a catch-all reaching it by accident, which is G8/G11's
    subject; this helper answers "which lane IS the tier's own", and an
    expanded `M_UNIX` would start answering that with `coverage-unix`.
    """
    selecting = []
    for target, recipe in _makefile_recipes().items():
        for expr in re.findall(r'-m\s+"([^"]*)"', recipe):
            if marker in {term.strip() for term in expr.split(" and ")}:
                selecting.append(target)
                break
    return selecting


def _workflows() -> "dict[str, dict]":
    """Every workflow under `.github/workflows/`, by filename."""
    root = CHECKOUT_ROOT / ".github" / "workflows"
    return {path.name: yaml.safe_load(path.read_text()) for path in sorted(root.glob("*.yml"))}


def _workflow_jobs_invoking(target: str) -> "list[tuple[str, str]]":
    """`(workflow filename, job name)` for each job whose `run` step calls `make <target>`.

    Searched across every workflow rather than inside one this function names,
    because WHICH workflow a lane runs in is a scheduling decision and not part
    of the property being guarded: the BusyBox tier runs per-push in `ci.yml`,
    the conformance tier runs nightly because its cell draw is random per run,
    and either could move without the tier's coverage changing at all. A guard
    pinned to a filename would go red on that move instead of following it.

    Word-boundary on both sides, with `(?![-\\w])` closing the right-hand
    side: `make busybox-cache` primes the cache and runs no tests, so a plain
    substring match would report the tier covered by the one target that most
    looks like the lane and least is it. That is a live case rather than a
    hypothetical one — nightly's `conformance-hermetic` job runs
    `make busybox-cache` and then `make conformance`, so a loose match there
    would credit the BusyBox lane to a job that never runs it.
    """
    pattern = rf"\bmake\b[^\n&|;]*\b{re.escape(target)}\b(?![-\w])"
    return [
        (filename, job_name)
        for filename, workflow in _workflows().items()
        for job_name, job in workflow.get("jobs", {}).items()
        if any(re.search(pattern, step["run"]) for step in job.get("steps", []) if "run" in step)
    ]


def _jobs_outside_failure_reporting(running: "list[tuple[str, str]]") -> "list[str]":
    """`workflow:job` for each invoking job whose own workflow would not report its failure.

    Both workflows that run an opt-in tier today carry a `report-failure` job
    wired to a `needs` list — that list is how a broken `main` opens an issue
    instead of waiting for someone to watch the Actions tab. Two ways a job
    falls outside it, and a guard that checked only the second would pass
    vacuously on a workflow that has no reporter at all, so both are named.
    """
    workflows = _workflows()
    offenders: "list[str]" = []
    for filename, job_name in running:
        reporter = workflows[filename]["jobs"].get("report-failure")
        if reporter is None:
            offenders.append(f"{filename}:{job_name} (that workflow has no report-failure job)")
            continue
        needs = reporter.get("needs") or []
        if isinstance(needs, str):
            needs = [needs]
        if job_name not in needs:
            offenders.append(f"{filename}:{job_name} (absent from report-failure's `needs`)")
    return offenders


def _advisory_jobs(running: "list[tuple[str, str]]") -> "list[str]":
    """`workflow:job` for each invoking job that reports success whatever it finds.

    A job can be present, wired into `needs`, and still not matter:
    `continue-on-error: true` is the cheapest possible way to neutralise a tier
    while every other assertion about it stays green.
    """
    workflows = _workflows()
    return [
        f"{filename}:{job_name}"
        for filename, job_name in running
        if workflows[filename]["jobs"][job_name].get("continue-on-error") is True
    ]


def test_ci_runs_the_busybox_lane():
    """G8c: a lane nothing invokes is the same evaporated coverage as no lane.

    G8b pins that an opt-in Makefile lane EXISTS; it cannot see whether
    anything ever runs it, and for a while nothing did. The tier needs no qemu
    on an x86_64 runner — `ubuntu-latest` executes the artifacts natively — so
    there was never a technical reason for the gap, only the order the work
    landed in. Asserted against the workflows rather than against a job name of
    this test's choosing: the lane is derived from the Makefile and the
    invocation is looked for across every job of every workflow, so renaming
    either end — or moving the job between workflows — moves the guard instead
    of breaking it.

    Also pins the job into its workflow's `report-failure` `needs`. That list
    is how a broken `main` opens an issue instead of waiting for someone to
    watch the Actions tab; a job absent from it fails silently in exactly the
    case the reporting exists for.
    """
    lanes = _makefile_targets_selecting("busybox")
    assert lanes, "no Makefile target positively selects `-m busybox` (G8b covers this)"

    running = sorted({pair for lane in lanes for pair in _workflow_jobs_invoking(lane)})
    assert running, (
        f"no CI job invokes any of {lanes} — every default lane excludes "
        f"`-m busybox` (G8), so the whole tier runs nowhere in CI"
    )

    unreported = _jobs_outside_failure_reporting(running)
    assert not unreported, (
        f"{unreported} run the BusyBox lane but their failure opens no tracking "
        f"issue, so a broken main waits for someone to watch the Actions tab"
    )

    advisory = _advisory_jobs(running)
    assert not advisory, (
        f"{advisory} run the BusyBox lane with `continue-on-error: true`, so the "
        f"tier can fail without failing anything — decorative, not blocking"
    )


def test_e2e_conftest_autostamps_e2e():
    """G3: the e2e/ conftest stamps `e2e` by directory (mirrors G1)."""
    from tests.e2e import conftest as e2e

    e2e_root = Path(e2e.__file__).parent

    class _FakeItem:
        def __init__(self, path: Path) -> None:
            self.path = path
            self.added: list[str] = []

        def add_marker(self, marker) -> None:
            self.added.append(getattr(marker, "name", str(marker)))

    item = _FakeItem(e2e_root / "config" / "test_example.py")
    # The e2e hook is a wrapper (wrapper=True): the stamp runs pre-yield, the
    # offender re-append post-yield — drive both halves like pluggy would.
    gen = e2e.pytest_collection_modifyitems(config=None, items=[item])
    next(gen)
    with contextlib.suppress(StopIteration):
        gen.send(None)
    assert "e2e" in item.added


# --- The host-contract conformance tier (tests/conformance/) ------------------
#
# The BusyBox guards above are the template, and the resource is different:
# this tier stands up a throwaway non-root sshd on 127.0.0.1 and runs the five
# pinned BusyBox artifacts as local subprocesses, one cell at a time. What makes
# it need the same family of guards is the shape of its exclusion, not its cost:
# a conformance test carries none of the markers M_HOSTLESS negates, so it
# satisfies every clause of every catch-all and is SELECTED by the ordinary
# gates unless `not conformance` is spelled out. That became live the moment
# `tests/conformance` joined `testpaths`, which it had to — see G11e.
#
# G11c carries the BusyBox tier's "CI actually runs the lane" rule here, and it
# is younger than the rest of this family: it was left out on purpose while no
# workflow under .github/workflows mentioned `conformance` at all, since a
# guard asserting CI ran the tier would then have been red on arrival. The
# nightly `conformance-hermetic` job closed that, so the rule is now a test
# rather than a note explaining its own absence.
#
# One difference from G8c's tier, and it is a property of the lane rather than
# an accident of where the work landed: this one is NIGHTLY, not per-push,
# because each run draws its cells at random off the session seed, so a
# per-push gate could fail an unrelated PR on pre-existing breakage in a cell
# nothing had drawn before. G11c therefore asserts that SOME workflow job runs
# the lane, never that a particular workflow does.


def test_conformance_conftest_autostamps_conformance():
    """G10: the tests/conformance/ conftest stamps `conformance` by directory.

    Same mechanism as G1/G3/G9 and the same invisible failure: an unmarked new
    file here rides every catch-all lane, and the first thing it does is bind a
    listening sshd and exec real BusyBox binaries inside `make coverage`.

    Importing that conftest is cheap and offline, which is why this guard can
    live in the no-VM unit gate at all: it resolves the cell space at import
    (measured 0.22s here) and `tests/conformance/_cells.py` deliberately defers
    every busybox.net fetch to the opener, so nothing is downloaded by the
    import alone.

    Read the name narrowly: this calls the hook, so it proves what the hook
    does and NOT that the stamp lands before pytest deselects on the marker.
    That ordering was measured separately, by dropping an unmarked throwaway
    module into this tree — it was deselected by `-m "not conformance"` under a
    path-named run, under a path-less run, and under a path-less run with
    `testpaths` narrowed to this tree — and it cannot be pinned by a committed
    guard, because the hostile condition it needs is an unmarked module here,
    which G10b forbids. G10b is what makes the ordering moot; G11g is what
    watches a real collection.
    """
    from tests.conformance import conftest as conf

    conf_root = Path(conf.__file__).parent

    class _FakeItem:
        def __init__(self, path: Path) -> None:
            self.path = path
            self.added: list[str] = []

        def add_marker(self, marker) -> None:
            self.added.append(getattr(marker, "name", str(marker)))

    item = _FakeItem(conf_root / "test_example.py")
    conf.pytest_collection_modifyitems(config=None, items=[item])
    assert "conformance" in item.added

    outsider = _FakeItem(TESTS_ROOT / "unit" / "test_example.py")
    conf.pytest_collection_modifyitems(config=None, items=[outsider])
    assert "conformance" not in outsider.added, (
        "the stamp must be scoped to its own tree — a hook that marks every "
        "item it is handed would deselect the whole suite from the default lanes"
    )


def test_every_conformance_test_declares_the_marker_it_is_also_stamped_with():
    """G10b: `tests/conformance/conftest.py` calls those `pytestmark`s LOAD-BEARING.

    That conftest asks a reader not to simplify them away as redundant with the
    stamp, and its reasons survive only while they are there: the stamp cannot
    outlive its own file, so deleting or renaming that conftest silently returns
    every contract here to the catch-all lanes; and the stamp's effect depends
    on collection-hook ORDER, which in this repository varies with the invocation
    shape, while a `pytestmark` is attached at item construction and does not.
    G9b exists because the same request went unenforced for the BusyBox tier and
    deleting the decorators left it green.

    Stated over test FUNCTIONS but satisfied by a module-level `pytestmark`,
    which is how all three contract modules declare it today: the count is what
    keeps the guard honest when a module stops declaring it and its functions
    have to answer one at a time. Written to count every test function it walks
    rather than skipping a module that declares the marker for them, so the
    premise assertion below measures the tier and not the leftovers.
    """
    tier = TESTS_ROOT / "conformance"
    assert tier.is_dir(), (
        "tests/conformance vanished — the G10b declaration guard is scanning nothing"
    )

    seen = 0
    offenders: list[str] = []
    for module in sorted(tier.rglob("test_*.py")):
        tree = ast.parse(module.read_text())
        declared_for_the_module = "conformance" in _module_pytestmark_names(tree)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("test_"):
                continue
            seen += 1
            if not declared_for_the_module and "conformance" not in _decorator_marker_names(node):
                offenders.append(f"{module.relative_to(TESTS_ROOT)}::{node.name}")
    assert seen, "no test function found under tests/conformance (guard misparse?)"
    assert not offenders, (
        f"these tests are stamped `conformance` by tests/conformance/conftest.py "
        f"but do not say so themselves: {offenders}. The stamp depends on "
        f"collection-hook order and cannot survive its own file being renamed; "
        f"the declaration is what still holds in those cases. Add a module-level "
        f"`pytestmark`, or `@pytest.mark.conformance` per test."
    )


def test_catchall_lanes_exclude_conformance():
    """G11: no default lane may stand up an sshd and run BusyBox subprocesses.

    The mirror of G8, with the clause that makes it necessary rather than
    merely tidy: the `conformance` marker is the ONLY thing that keeps this tree
    out of a negation-only selector. A conformance test carries no
    integration/embedded/stability/browser/busybox marker, so every `not X` in
    an existing catch-all is already satisfied and the tree is selected by
    default — unlike the BusyBox tier, which at least shares no directory with
    the lanes that could reach it.

    Both surfaces, because both are hand-edited and they are not checked
    against each other anywhere else: `nox -s tests_hostless_unit` runs on five
    Pythons in CI, so a clause present in the Makefile and missing from
    noxfile.py is an escape that only CI would find.
    """
    makefile = _makefile_marker_expressions((CHECKOUT_ROOT / "Makefile").read_text())
    nox = _nox_marker_expressions()
    for label, exprs in (("Makefile", makefile), ("noxfile.py", nox)):
        catchall = _catchall(exprs)
        assert catchall, f"no catch-all -m expressions found in {label} (guard misparse?)"
        offenders = [e for e in catchall if "not conformance" not in e]
        assert not offenders, (
            f"{label} catch-all lanes missing 'not conformance' — each would bind "
            f"a throwaway sshd on 127.0.0.1 and exec real BusyBox artifacts as "
            f"subprocesses, once per drawn cell: {offenders}"
        )


def test_the_conformance_tier_still_has_a_lane():
    """G11b: excluding a tier everywhere and running it nowhere is not a fix.

    G11's mirror of G8b, and it stops at existence on purpose: whether anything
    ever RUNS that lane is a separate question with a separate failure mode,
    and G11c is what asks it.
    """
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    positive = [
        e for e in _makefile_marker_expressions(makefile) if "conformance" in e.split(" and ")
    ]
    assert positive, (
        "no Makefile lane positively selects `-m conformance`, so the tier G11 "
        "excludes from every default lane now runs nowhere"
    )


def test_ci_runs_the_conformance_lane():
    """G11c: a lane nothing invokes is the same evaporated coverage as no lane.

    G8c's rule for this tier, and the same asymmetry with its sibling: G11b
    pins that an opt-in Makefile lane exists, which is a claim about the
    Makefile alone and stays green while nothing anywhere runs it. That was
    literally the state of this tier for three commits — every catch-all in
    both build files excluded it (G11) and no workflow mentioned it — which is
    a tier excluded everywhere and run nowhere, the deletion G11b exists to
    forbid, one level up.

    Derived at both ends rather than asserted against names of this test's
    choosing: the lane comes out of the Makefile and the invocation is looked
    for across every job of every workflow. So the job may be renamed, and the
    lane may be renamed, and it may move between workflows, and the guard
    follows it — which matters more here than for the BusyBox tier, because
    WHERE this lane runs is not settled the way that one's is. It is nightly
    today for a stated reason (the draw is random per run, so a per-push gate
    could fail an unrelated PR on pre-existing breakage in a never-drawn
    cell), and item 5 of the same workstream adds a second failure condition
    to that job.

    The `report-failure` half is not decoration on a nightly job — it is the
    half that matters MORE at night. Nobody watches a 06:00 UTC run; the
    tracking issue is the only thing that turns a red nightly into something
    anyone sees. And `continue-on-error: true` is named for G8c's reason: a
    job can be present, wired into `needs`, and still report success whatever
    it finds.
    """
    lanes = _makefile_targets_selecting("conformance")
    assert lanes, "no Makefile target positively selects `-m conformance` (G11b covers this)"

    running = sorted({pair for lane in lanes for pair in _workflow_jobs_invoking(lane)})
    assert running, (
        f"no workflow job invokes any of {lanes} — every default lane excludes "
        f"`-m conformance` (G11), so the host-contract conformance tier is "
        f"excluded everywhere and runs nowhere in CI"
    )

    unreported = _jobs_outside_failure_reporting(running)
    assert not unreported, (
        f"{unreported} run the conformance lane but their failure opens no "
        f"tracking issue — and this lane runs at night, where the issue is the "
        f"only thing anyone sees"
    )

    advisory = _advisory_jobs(running)
    assert not advisory, (
        f"{advisory} run the conformance lane with `continue-on-error: true`, so "
        f"a contract violation fails nothing — decorative, not blocking"
    )


def test_no_lane_but_the_conformance_lane_can_select_the_conformance_tier():
    """G11d: stated over what a lane can SELECT, not over the shape of its expression.

    G8d's rule applied to this tier, and the reason it is not redundant with
    G11 is the reason it was not redundant with G8: G11 only inspects the
    negation-only expressions, so a POSITIVE selector that happens to share a
    marker with this tree is outside its domain. That is not hypothetical for
    the family — Tier 1 of the BusyBox suite was auto-stamped `integration` for
    one commit and `M_UNIX` began selecting it — and the fix there was a FILE
    MOVE, which nothing in a marker expression records. Measured today: the
    modules here end up carrying `conformance` and nothing else, so no lane
    outside the opt-in one can reach them; that premise is re-derived on every
    run rather than remembered.

    Reads the two build files only: `scripts/stability_campaign.py` spells no
    lane of its own (`test_the_stability_campaign_spells_no_lane_of_its_own`).
    """
    offenders = _lanes_reaching_tier_unasked("conformance")
    assert not offenders, (
        f"these lanes reach the conformance tier without asking for it, so each "
        f"stands up a throwaway sshd and runs the pinned BusyBox artifacts as "
        f"subprocesses: {offenders}. Add `not conformance`, or move the tier out "
        f"of a directory whose conftest stamps a marker they select."
    )


def test_the_conformance_tier_is_visible_to_a_pathless_run():
    """G11e: a tier absent from `testpaths` is not excluded, it is missing.

    `make conformance` is `pytest -m conformance` with NO path argument, and a
    path-less invocation collects `testpaths` and nothing else. G8e records the
    BusyBox version of this failure as a silent one — the lane reported a
    smaller number and stayed green. This tier's version is LOUD and that is
    worth writing down, because it changes what to look for: with
    `tests/conformance` absent, the lane selects nothing at all, and pytest
    exits 5 on an empty selection, which aborts the make recipe. Measured
    during Task 1 of this workstream: `no tests collected (7901 deselected)`,
    exit 5.

    Both failures have the same fix and the same guard, so this asserts
    membership rather than either symptom. Derived from where the marked
    modules actually live, so a new directory carrying them is covered the day
    it lands.
    """
    roots = [CHECKOUT_ROOT / p for p in pyproject_testpaths(CHECKOUT_ROOT)]
    assert roots, "no testpaths in pyproject.toml (guard misparse?)"

    directories = _directories_carrying("conformance")
    assert directories, "no directory holds a conformance-marked module (guard misparse?)"
    invisible = sorted(
        str(d.relative_to(CHECKOUT_ROOT))
        for d in directories
        if not any(root == d or root in d.parents for root in roots)
    )
    assert not invisible, (
        f"{invisible} hold conformance-marked tests but lie outside `testpaths`, "
        f"so a path-less `pytest -m conformance` never collects them — the lane "
        f"selects nothing, pytest exits 5, and `make conformance` aborts"
    )


def test_a_lane_that_selects_by_path_cannot_reach_the_conformance_tier():
    """G11f: every guard above reasons over `-m`. A lane need not have one.

    G8f's rule, and this tier is more exposed to it than the BusyBox one: a
    path-LESS invocation with no marker expression collects all of `testpaths`,
    which since Task 3 includes `tests/conformance`. So the widest possible lane
    is the one none of G11/G11d/G11e can judge.

    Inherits G8f's surface bound verbatim: this parses `Makefile` and
    `noxfile.py`, and does NOT see a raw
    `pytest` written into a GitHub workflow step or one buried inside
    `bash -c "..."`.
    """
    testpaths = [CHECKOUT_ROOT / p for p in pyproject_testpaths(CHECKOUT_ROOT)]
    assert testpaths, "no testpaths in pyproject.toml (guard misparse?)"

    carrying = _modules_carrying("conformance")
    assert carrying, "no module carries the conformance marker (tier deleted? guard misparse?)"

    surfaces = (
        ("Makefile", _makefile_pytest_invocations((CHECKOUT_ROOT / "Makefile").read_text())),
        ("noxfile.py", _python_pytest_invocations(_NOXFILE)),
    )
    markerless: "list[tuple[str, list[str]]]" = []
    for label, invocations in surfaces:
        assert invocations, f"no pytest invocation found in {label} (guard misparse?)"
        # A ``--collect-only`` lane imports every module it names and executes
        # none: the tier's side effects — the artifact download here, the
        # throwaway sshd in G11f — live in test bodies and fixtures, which
        # collection never reaches. ``collect-check`` is such a lane on purpose
        # (a forgotten ``git add`` of a marked module is exactly what it exists
        # to catch), so it is exempt from a rule about what a lane RUNS.
        markerless += [
            (label, tokens)
            for tokens in invocations
            if "-m" not in tokens and "--collect-only" not in tokens
        ]
    assert markerless, (
        "no `-m`-less pytest invocation found in any surface (guard misparse?) — "
        "this rule is about the lanes marker reasoning cannot see, so with none "
        "of them in view it proves nothing"
    )

    offenders: "list[str]" = []
    for label, tokens in markerless:
        roots = _selected_roots(tokens) or testpaths
        reached = sorted(
            {
                str(module.relative_to(CHECKOUT_ROOT))
                for module in carrying
                for root in roots
                if root == module or root in module.parents
            }
        )
        if reached:
            argv = " ".join(tokens[tokens.index("pytest") :])
            offenders.append(f"{label}: `{argv}` reaches {reached}")
    assert not offenders, (
        f"these lanes pick their tests by PATH with no `-m` expression, so "
        f"nothing deselects the conformance tier: each stands up a throwaway "
        f"sshd and runs the pinned BusyBox artifacts as subprocesses. "
        f'{offenders}. Add `-m "not conformance"`, or move the marked modules '
        f"out of the paths the lane names."
    )


@pytest.mark.timeout(_CHILD_COLLECTION_TIMEOUT_S + 30)
def test_the_hostless_catchall_collects_the_conformance_tree_and_deselects_it():
    """G11g: the one reading no static scan can take — a real pathless collection.

    Every guard above reads build files and conftests as TEXT. None of them can
    see whether the marker is actually attached by the time pytest deselects on
    it, and that ordering is not obvious: `tests/conformance/conftest.py` is an
    *initial* conftest under any path-less run (it is reached through
    `testpaths`), initial conftests register early and therefore run LATE among
    same-hook plugins, and the mark plugin's deselection is one of those hooks.
    The conftest's own note records that this repository's collection-hook order
    varies with the invocation shape, which is why it refuses to stamp
    `xdist_group`.

    So this runs `make coverage`'s own selector — `M_HOSTLESS`, read out of the
    Makefile rather than retyped — in a subprocess, path-less, exactly as the
    gate does, and asserts BOTH halves of the property that matters:

    - no `tests/conformance/` node id survives the selection, and
    - the tree was nevertheless COLLECTED, evidenced by the draw line the
      conformance conftest logs at session start.

    Both, because "excluded" and "invisible" are the same green from one side.
    Dropping `tests/conformance` from `testpaths` would satisfy the first
    assertion alone while deleting the tier from the repository; G11e catches that
    statically and this catches it in the shape the lane actually runs.

    A subprocess and not an in-process `Config`: this suite's own `addopts`
    would be inherited, and the property is about a whole collection, not about
    an ini value. `PYTEST_ADDOPTS` is cleared for the child for the same reason
    Task 4's end-to-end sampler test clears it — an ambient `-n auto` would put
    the draw line on a worker whose log never reaches this pipe. `-n0` for the
    same reason.
    """
    variables = _makefile_marker_variables((CHECKOUT_ROOT / "Makefile").read_text())
    hostless = variables.get("M_HOSTLESS")
    assert hostless, "M_HOSTLESS not found in the Makefile (renamed? update G11g)"

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-m",
            hostless,
            "--collect-only",
            "-q",
            "-n0",
            "--no-cov",
            "-p",
            "no:cacheprovider",
        ],
        cwd=str(CHECKOUT_ROOT),
        env=conformance_child_env(),
        capture_output=True,
        text=True,
        timeout=_CHILD_COLLECTION_TIMEOUT_S,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"collection failed (rc={result.returncode}):\n{output}"

    selected = [line for line in output.splitlines() if line.startswith("tests/conformance/")]
    assert not selected, (
        f"M_HOSTLESS ({hostless!r}) selected {len(selected)} conformance tests, so "
        f"`make coverage` would stand up a throwaway sshd and run the pinned "
        f"BusyBox artifacts as subprocesses. First few: {selected[:3]}"
    )

    drew = _session_draws(output)
    assert len(drew) == 1, (
        f"the conformance tree logged {len(drew)} session draws under a path-less "
        f"collection, expected exactly 1 — with none, the tree was never "
        f"collected at all and the assertion above passed by the tier being "
        f"MISSING rather than excluded (see G11e):\n{output[-2000:]}"
    )


def _selection_of(line: str) -> "tuple[str, ...]":
    """The selection words of a draw line: its ``entries=...``, ``legs=...``, ``terminals=...``,
    ``landings=...``, ``logins=...``, ``draw=...`` (a module's own) and each ``+<extra>``, which
    are each part of what the draw is memoised on; none for the session's draw."""
    words = line.split("conformance: venue=", 1)[1].split()[1:]
    kinds = ("entries=", "legs=", "terminals=", "landings=", "logins=", "draw=", "+")
    return tuple(word for word in words if word.startswith(kinds))


def _session_draws(output: str) -> "list[str]":
    """The session-start draw lines in *output*, after checking the per-selection ones.

    ``tests/conformance/conftest.py`` logs the session's draw once
    (``pytest_sessionstart``) and, beside it, one draw per distinct
    selection and extras (``_drawn_for``, ``venue=<v> [entries=...]
    [legs=...] [terminals=...] [landings=...] [logins=...]
    [draw=...] [+<extra>...]``). Those draws are memoised, so each must appear
    at most once; the session draw is what says the tree was collected, and
    is returned.
    """
    venue = [line for line in output.splitlines() if "conformance: venue=" in line]
    selections = [_selection_of(line) for line in venue if _selection_of(line)]
    assert len(selections) == len(set(selections)), (
        f"a per-selection draw was logged twice, so its memo did not hold: {selections}"
    )
    return [line for line in venue if not _selection_of(line)]


def test_no_labless_lane_can_select_the_bed_marked_conformance_tests():
    """G11h: the `conformance` marker keeps the tree out of DEFAULT gates only.

    It cannot keep anything out of `make conformance`, which selects that
    marker on purpose — and that lane runs nightly in CI with no lab attached.
    Almost everything under tests/conformance/ is safe there because the tree
    is HERMETIC unless `OTTO_CONFORMANCE_BED=1` is set, so the venue knob is
    what decides whether a contract reaches hardware.

    The bed openers' witness is the exception the knob does not govern: it
    opens a real lab VM on every run, whichever venue is selected, because an
    opener verified only by a probe someone deleted is the defect it exists to
    prevent. So it carries `conformance_bed` and the hermetic lane subtracts
    it, and this is the guard on that subtraction — stated over what each lane
    can SELECT, the G8d/G11d reading, rather than over the shape of any one
    expression.

    THE EXEMPTION IS THE VENUE KNOB, NOT A TARGET NAME. A lane whose recipe
    sets `OTTO_CONFORMANCE_BED` is asking for the bed by definition and may
    select these tests; item 5 of this workstream adds exactly such a target.
    Keying on the knob rather than on `conformance-bed` means that target is
    covered the day it lands and cannot be spelled into an exemption by
    accident.

    NOT PAIRED with a "the bed-marked tests still have a lane" mirror, and the
    omission is deliberate rather than forgotten: no lane runs them yet (item
    5 is where `make conformance-bed` lands), so that guard would be red on
    arrival — the same reason G11c was left out until the nightly job existed.
    It belongs with the target, not ahead of it.
    """
    bed_sets = _marker_sets_of_modules_carrying("conformance_bed")
    assert bed_sets, "no module carries `conformance_bed` (guard misparse?)"

    recipes = _makefile_recipes()
    lanes = _makefile_targets_selecting("conformance")
    assert lanes, "no Makefile target positively selects `-m conformance` (G11b covers this)"
    # A recipe that EMPTIES the knob (`make conformance`) asks for the hermetic venue.
    asks_for_the_bed = _makefile_targets_setting("OTTO_CONFORMANCE_BED")
    assert "conformance" in lanes
    assert "conformance" not in asks_for_the_bed

    offenders = []
    for lane in lanes:
        recipe = recipes[lane]
        if lane in asks_for_the_bed:
            continue
        offenders += [
            f"{lane}: {expr!r}"
            for expr in re.findall(r'-m\s+"([^"]*)"', recipe)
            if any(_can_select(expr, markers) for markers in bed_sets)
        ]
    assert not offenders, (
        f"these lanes select the conformance tier without asking for the bed, yet can "
        f"reach the `conformance_bed` tests, which open a real lab VM on every run: "
        f"{offenders}. That lane runs in CI with no lab. Add `and not conformance_bed`, "
        f"or set OTTO_CONFORMANCE_BED in the recipe if the lane really does want the bed."
    )


# --- The bed VENUE of the conformance tier (OTTO_CONFORMANCE_BED) -------------
#
# Everything above reasons about the `conformance` MARKER, which decides which
# tests a lane collects. The guards below reason about the venue KNOB, which
# decides what those tests reach when they run, and the two are independent:
# the whole tree is hermetic under `make conformance` and drives real lab
# hardware — Linux VMs, five BusyBox guests over telnet, and Zephyr guests
# whose consoles serve exactly ONE client — under `make conformance-bed`. The
# same test id means both things depending on one environment variable.
#
# So the marker guards cannot see this hazard at all. A default lane that set
# the knob would still deselect every conformance item (G11 holds), and would
# still resolve the BED space at collection: `tests/conformance/conftest.py`
# calls `resolve_space()` at import, which under the knob reads the bed's lab
# data and builds a host per element through otto's factory. That is on the collection
# path of every path-less run in the suite, so a stray knob makes `make
# coverage` depend on lab data it has no business reading, and a CI job that
# set it would fail collection for a reason that says nothing about otto.


def _makefile_simple_variables(text: str) -> "dict[str, str]":
    """Every ``NAME := value`` / ``NAME ?= value`` definition in the Makefile.

    Wider than :func:`_makefile_marker_variables`, which sees only the shared
    ``M_*`` marker expressions, because a lane's ENVIRONMENT is spelled with
    ordinary variables (``CONFORMANCE_CELLS``, ``LEAK_DETECT``) and a scanner
    that could not expand them would read a recipe's env as the literal text
    ``$(CONFORMANCE_CELLS)``.

    Recursive ``=`` assignments are deliberately out: nothing in this file's
    lanes uses one, and expanding a recursive definition correctly means
    implementing make's deferred evaluation. A missed variable surfaces as an
    unexpanded ``$(...)`` that :func:`_makefile_recipe_env` refuses rather than
    passes on.
    """
    return dict(re.findall(r"^([A-Z][A-Z0-9_]*)\s*[:?]=\s*(.*?)\s*$", text, re.MULTILINE))


def _expand_makefile_refs(value: str, variables: "dict[str, str]") -> str:
    """*value* with every ``$(NAME)`` reference to a known variable substituted.

    Iterated, because these definitions nest (``TIMEOUT_CMD`` names
    ``LANE_TIMEOUT``), and bounded so a variable that referenced itself
    cannot spin. Unknown references — ``$(call ...)``, ``$(1)``, a function
    call — are left in place ON PURPOSE: this returns text for a caller to
    judge, and a silent drop is how a scanner starts reading a recipe that is
    not there.
    """
    for _ in range(10):
        expanded = re.sub(
            r"\$\(([A-Z][A-Z0-9_]*)\)", lambda m: variables.get(m.group(1), m.group(0)), value
        )
        if expanded == value:
            return expanded
        value = expanded
    return value


def _makefile_recipe_env(recipe: str, variables: "dict[str, str]") -> "dict[str, str]":
    """The ``NAME=value`` environment a recipe prefixes its command with.

    Upper-case names only, which is what separates an environment assignment
    from the option spellings that share its shape: ``--kill-after=10s``,
    ``--junitxml=...`` and ``--randomly-seed=N`` are all lower-case, and a
    pattern that matched them would hand a caller flags to put in ``env``.

    The WHOLE recipe is expanded before the scan, not just the values, so a
    lane that exports through a shared variable is seen exporting it -- the
    way ``LEAK_DETECT`` arms the asyncio leak detector across a dozen lanes
    without any of them naming ``OTTO_DETECT_ASYNCIO_LEAKS``. A reference this file's
    definitions cannot resolve survives into the value it landed in, so a
    caller that needs a real value can see that it did not get one instead of
    exporting ``$(SOMETHING)`` to a child process.
    """
    joined = _expand_makefile_refs(recipe.replace("\\\n", " "), variables)
    return dict(re.findall(r"(?<![-\w.])([A-Z][A-Z0-9_]*)=(\S+)", joined))


def _makefile_targets_setting(variable: str) -> "dict[str, str]":
    """Target name -> recipe, for every Makefile target whose recipe exports *variable*.

    Derived rather than named, for :func:`_makefile_targets_selecting`'s
    reason: the lane may be renamed and the guards should follow it. Reads the
    EXPANDED recipe, so a lane that set the knob through a shared variable —
    the way ``LEAK_DETECT`` arms the leak detector — is seen as setting it.
    """
    variables = _makefile_simple_variables((CHECKOUT_ROOT / "Makefile").read_text())
    return {
        target: recipe
        for target, recipe in _makefile_recipes().items()
        if variable in _makefile_recipe_env(recipe, variables)
    }


def test_the_bed_venue_of_the_conformance_tier_has_a_lane():
    """G11i: G11h's missing mirror — the one it says belongs with the target.

    G11h forbids a lab-less lane from selecting the `conformance_bed` tests
    and records, in its own docstring, that it ships without the paired "and
    they still have a lane" guard because at the time nothing ran them: that
    guard would have been red on arrival, the same reason G11c waited for
    nightly's job to exist. `make conformance-bed` is the lane, so the mirror
    lands with it.

    TWO HALVES, because the marker and the venue knob are different claims and
    a lane can satisfy either alone. A lane that selects the bed-marked tests
    but never sets `OTTO_CONFORMANCE_BED` runs the openers' witness against
    real hardware while every OTHER contract in the tree stays hermetic — so
    `tests/conformance/_bed.py`, `_lab_context.py` and the whole bed resolver
    would be code no lane exercises. A lane that sets the knob but cannot
    reach the bed-marked tests is the deletion G11b forbids one level up.

    Stated over what the lane can SELECT (the G8d/G11d/G11h reading) rather
    than over the shape of its expression, and over what its recipe EXPORTS
    rather than over its name.
    """
    bed_sets = _marker_sets_of_modules_carrying("conformance_bed")
    assert bed_sets, "no module carries `conformance_bed` (guard misparse?)"

    lanes = _makefile_targets_setting("OTTO_CONFORMANCE_BED")
    assert lanes, (
        "no Makefile lane sets OTTO_CONFORMANCE_BED, so the conformance suite's "
        "BED venue — tests/conformance/_bed.py and everything it resolves from "
        "the bed's own lab data — is code no lane runs. `resolve_space()` "
        "dispatches to it and nothing asks"
    )

    reaching = [
        target
        for target, recipe in lanes.items()
        for expr in re.findall(r'-m\s+"([^"]*)"', recipe)
        if any(_can_select(expr, markers) for markers in bed_sets)
    ]
    assert reaching, (
        f"{sorted(lanes)} set OTTO_CONFORMANCE_BED but none of them can select the "
        f"`conformance_bed` tests {bed_sets} — the bed venue's own lane subtracts "
        f"the tests written to prove its openers work"
    )


def _lines_mentioning(text: str, name: str) -> "list[str]":
    """Non-comment lines of *text* naming *name*, whatever shape they set it in.

    COMMENT LINES ARE DROPPED, for :func:`_makefile_marker_expressions`'
    reason: the venue policy is documented in prose that quotes the real
    spelling, and a scanner reading documentation as configuration fails on
    the wrong thing. Measured -- this caught ``nightly.yml``'s own paragraph
    explaining why the bed venue is absent from CI, which is the opposite of
    a workflow setting it.

    A BARE MENTION AND NOT AN ASSIGNMENT SHAPE, and that is a correction a
    mutation forced. The first version of this matched ``name=`` or ``name:``,
    which reads every shell prefix and every YAML ``env:`` key -- and was
    BLIND to the ordinary Python spelling. Injecting
    ``session.env["OTTO_CONFORMANCE_BED"] = "1"`` into ``noxfile.py``'s
    hostless session left the guard GREEN, because the ``"]`` sits between the
    name and the ``=``. Widening to a mention covers ``environ[...] = ...``,
    ``monkeypatch.setenv(...)``, ``env={...: ...}`` and any spelling nobody
    has thought of yet.

    STATED BOUND, and it is the conservative direction on purpose: a
    non-comment DOCSTRING naming the knob on one of these surfaces is
    reported too. For a variable whose failure mode is a default gate driving
    real lab hardware, a guard that over-reports and is argued with beats one
    that under-reports and is trusted.
    """
    return [line for line in text.splitlines() if not line.strip().startswith("#") and name in line]


def test_only_a_conformance_lane_may_set_the_bed_venue_knob():
    """G11j: the exclusion half — no default gate may start driving the bed.

    The marker guards above cannot make this statement. `not conformance`
    deselects every item in the tree, so a catch-all that ALSO set
    `OTTO_CONFORMANCE_BED` would run nothing from it and stay green — while
    every path-less run in the suite paid for a bed-venue `resolve_space()` at
    collection, because `tests/conformance/conftest.py` resolves the space at
    IMPORT and `testpaths` puts that import on the collection path of `make
    coverage`. Measured under the knob: the bed space reads the bed's lab data
    and builds a host through otto's factory for every element it names.

    THE RULE IS ASYMMETRIC ACROSS SURFACES, and deliberately so. A Makefile
    lane MAY set the knob if it positively selects `-m conformance` — that is
    what `make conformance-bed` is, and G11k is what then keeps CI away from
    it. The other three surfaces may not set it at all: `noxfile.py`'s
    sessions are the five-Python CI matrix, `scripts/stability_campaign.py`
    drives soaks, and a GitHub workflow has no lab to reach in the first
    place. None of them has a reason to want the bed, so `mention it and you
    are wrong` is the honest rule there rather than a shape check.

    All four surfaces, and the ones beyond the build files are here for the
    reason G8d gives for reading `scripts/stability_campaign.py`: a lane this
    guard cannot see is protected only by nobody having written the wrong line
    there yet. Every workflow is read, not the one this test would have named:
    the knob could be set in a step's `env:`, in a job's, in the workflow's,
    or inside a `run:` line.
    """
    knob = "OTTO_CONFORMANCE_BED"

    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    variables = _makefile_simple_variables(makefile)
    offenders = [
        f"Makefile: {target}"
        for target, recipe in _makefile_recipes().items()
        if knob in _makefile_recipe_env(recipe, variables)
        and not any(
            "conformance" in {term.strip() for term in expr.split(" and ")}
            for expr in re.findall(r'-m\s+"([^"]*)"', recipe)
        )
    ]

    workflows = sorted((CHECKOUT_ROOT / ".github" / "workflows").glob("*.yml"))
    assert workflows, "no workflows found under .github/workflows (guard misparse?)"
    for label, path in (
        ("noxfile.py", _NOXFILE),
        ("scripts/stability_campaign.py", _STABILITY_CAMPAIGN),
        *((f".github/workflows/{path.name}", path) for path in workflows),
    ):
        offenders += [
            f"{label}: {line.strip()}" for line in _lines_mentioning(path.read_text(), knob)
        ]

    assert not offenders, (
        f"{knob} reaches a lane that did not ask for the bed: {offenders}. It drives "
        f"real lab hardware over a hop — Linux VMs, five BusyBox guests over telnet, "
        f"and Zephyr consoles that serve exactly one client — and none of these has a "
        f"lab; in CI there is none to have. A Makefile lane may set it only if it "
        f"positively selects `-m conformance` (`make conformance-bed` is that lane); "
        f"noxfile.py, scripts/stability_campaign.py and the workflows may not name it "
        f"outside a comment at all."
    )


def test_no_ci_workflow_invokes_the_bed_venues_lane():
    """G11k: the bed lane is the one lane CI must NOT run, and G11c is why.

    G11c asserts that some workflow job runs "the conformance lane", derived
    from `_makefile_targets_selecting("conformance")` — which since this item
    returns TWO targets, the hermetic one and the bed one. That guard is a
    union over them, so it is satisfied by either, and nightly's
    `conformance-hermetic` job satisfies it today. Nothing in it would object
    if the bed lane were the one CI ran, and CI has no lab: the run would fail
    at the first host it could not reach, or wedge a Zephyr console it could.

    This is the missing half, and it is stated the same derived way — the lane
    is whichever target exports the venue knob, and the search is across every
    workflow rather than inside one this test names, so the guard follows a
    renamed lane or a moved job instead of going red on it.
    """
    lanes = sorted(_makefile_targets_setting("OTTO_CONFORMANCE_BED"))
    assert lanes, "no Makefile lane sets OTTO_CONFORMANCE_BED (G11i covers this)"

    running = sorted({(lane, *pair) for lane in lanes for pair in _workflow_jobs_invoking(lane)})
    assert not running, (
        f"a workflow job runs the conformance suite's BED lane: {running}. CI has no "
        f"lab — no test1, no BusyBox guests, no Zephyr consoles — so every cell would "
        f"fail to open for the one reason that says nothing about otto. The bed venue "
        f"is a dev-VM lane; nightly's hermetic `make conformance` is what CI runs."
    )


def _conformance_part_targets() -> "dict[str, str]":
    """Target -> recipe for every target that runs a part of the bed selection (#1047).

    The parts' pytest command is the one `conformance_part` macro, written once, so no
    recipe names the venue knob or a marker expression of its own and the guards above, which
    read recipe text, do not see them. Found by the macro they call.
    """
    return {
        target: recipe
        for target, recipe in _makefile_recipes().items()
        if "$(call conformance_part," in recipe
    }


def _conformance_part_macro() -> str:
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    found = macro_definition(makefile, "conformance_part")
    assert found, "the Makefile defines no `conformance_part` macro (guard misparse?)"
    return found.group(1)


def test_the_parts_of_the_bed_lane_together_run_the_whole_selection_in_the_bed_venue():
    """G11i for the parts: the union of the parts is what reaches the bed and every host kind.

    G11i reads the recipe that exports the venue knob and selects `-m conformance`; the
    parts export it through one macro. So the same two halves are asserted of that macro: it
    sets the venue knob and the whole `conformance` selection (a part is a division of the
    items by the host, never by a marker), and between the targets that call it the parts
    are exactly the venue's, so a host kind no part owns cannot exist.
    """
    from tests.conformance._venue import PARTS

    macro = _conformance_part_macro()
    assert "OTTO_CONFORMANCE_BED=1" in macro
    assert 'pytest -m "conformance"' in macro, "the whole selection: the part divides it"
    assert "OTTO_CONFORMANCE_PART=$(1)" in macro
    parts = _conformance_part_targets()
    assert sorted(parts) == sorted(f"conformance-bed-{part}" for part in PARTS), sorted(parts)
    for target, recipe in parts.items():
        part = target.removeprefix("conformance-bed-")
        assert f"$(call conformance_part,{part})" in recipe, (target, recipe)


def test_no_ci_workflow_names_a_part_of_the_bed_lane():
    """G11k for the parts: a workflow job that names one would run it with no lab.

    ``bed.yml`` brings a lab up first and takes its lanes from ``scripts/bed/hosted.py``, so it
    names none. G11k derives the bed lane as whichever target exports the venue knob in its own
    recipe; a part exports it through a macro, so it is named here by the macro it calls.
    """
    lanes = sorted(_conformance_part_targets())
    assert lanes, "no Makefile target calls the conformance_part macro (G11i for parts covers this)"
    running = sorted({(lane, *pair) for lane in lanes for pair in _workflow_jobs_invoking(lane)})
    assert not running, (
        f"a workflow job names a part of the conformance suite's BED lane: {running}. Only "
        f"bed.yml has a lab, and it reads its lanes from scripts/bed/hosted.py; elsewhere every "
        f"cell would fail to open for the one reason that says nothing about otto."
    )


@pytest.mark.timeout(_CHILD_COLLECTION_TIMEOUT_S + 30)
def test_the_bed_lane_collects_the_bed_venue():
    """G11l: G11g's reading, taken on the other lane — a real collection.

    Every guard above this one reads build files as TEXT, and text cannot
    answer the question that matters here: whether the lane, run as written,
    reaches the venue it exists for. G11g takes that reading for the hostless
    catch-all and asserts BOTH halves of its property — nothing from the tree
    selected, and the tree nevertheless collected — because "excluded" and
    "invisible" are the same green from one side. The bed lane's halves are
    the mirror image: something from the tree IS selected, and what it
    resolved is the BED space rather than the hermetic one.

    Both are needed. A lane that collected nothing would exit 5 and abort the
    make recipe (G11e records that failure for this tier, measured: `no tests
    collected (7901 deselected)`), so the count half is not decoration. And a
    bed lane that quietly resolved the HERMETIC space would pass every other
    assertion in this file while running `make conformance` under a second
    name — the venue knob is one environment variable, and the failure of
    setting it wrongly is a green run that certified a loopback `sshd`.

    THE LANE IS READ OUT OF THE MAKEFILE, not retyped: the target is whichever
    one exports the venue knob, the child's environment is that recipe's own
    `NAME=value` prefix expanded through the Makefile's variables, and the
    marker expression is the recipe's own. A retyped copy is a test of the
    copy. An unexpandable `$(...)` fails loudly rather than being exported to
    a child as literal text.

    NO COUNT IS PINNED. The bed collection is seed-dependent whenever the lane
    samples (Task 4c measured 51 at `--randomly-seed=1` and 49 at 7 for the
    default budget of 8), and the exhaustive figure moves with the lab's own
    data. What is asserted instead survives both: that every host KIND the
    resolver reports is present in what the lane collected. That is the
    crossing this venue exists for — a contract asserted over a Linux VM, a
    BusyBox guest over telnet and a Zephyr console — and it is the property a
    narrowed budget would silently take away.

    A subprocess and not an in-process `Config`, for G11g's reason: this
    suite's own `addopts` would be inherited. `-n0` and an emptied
    `PYTEST_ADDOPTS` keep the draw line on the process whose output this
    reads.
    """
    lanes = _makefile_targets_setting("OTTO_CONFORMANCE_BED")
    assert lanes, "no Makefile lane sets OTTO_CONFORMANCE_BED (G11i covers this)"
    variables = _makefile_simple_variables((CHECKOUT_ROOT / "Makefile").read_text())
    for target, recipe in sorted(lanes.items()):
        _assert_lane_collects_the_bed_venue(target, recipe, variables)


def _assert_lane_collects_the_bed_venue(
    target: str, recipe: str, variables: "dict[str, str]"
) -> None:
    """One knob-setting lane's collection, asserted. See G11l for the reasoning.

    Split out of the test so the guard covers EVERY lane that sets the venue
    knob rather than a first-sorted one -- there is one today, and a second
    would otherwise be the lane nobody checked.
    """
    from tests.conformance._bed import bed_space

    lane_env = _makefile_recipe_env(recipe, variables)
    unresolved = {name: value for name, value in lane_env.items() if "$(" in value}
    assert not unresolved, (
        f"`make {target}` sets {unresolved} and this guard could not expand it, so it "
        f"cannot run the lane the Makefile describes — teach "
        f"`_makefile_simple_variables` the definition rather than dropping the value"
    )

    expressions = re.findall(r'-m\s+"([^"]*)"', recipe)
    assert len(expressions) == 1, (
        f"`make {target}` has {len(expressions)} `-m` expressions {expressions}; this "
        f"guard runs the lane's selector and does not know which one to take"
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-m",
            expressions[0],
            "--collect-only",
            "-q",
            "-n0",
            "--no-cov",
            "-p",
            "no:cacheprovider",
        ],
        cwd=str(CHECKOUT_ROOT),
        env=conformance_child_env(**lane_env),
        capture_output=True,
        text=True,
        timeout=_CHILD_COLLECTION_TIMEOUT_S,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, (
        f"`make {target}`'s selector failed to collect (rc={result.returncode}). "
        f"An empty selection exits 5, which aborts the make recipe:\n{output[-3000:]}"
    )

    selected = [line for line in output.splitlines() if line.startswith("tests/conformance/")]
    assert selected, (
        f"`make {target}` collected nothing from tests/conformance/, so the bed venue "
        f"has no lane: either the selector reaches other trees only, or the tree left "
        f"`testpaths` and this path-less invocation never saw it (G11e). Where it "
        f"reaches nothing at all pytest exits 5 and the recipe aborts, which the "
        f"return-code assertion above catches first:\n{output[-2000:]}"
    )

    drew = _session_draws(output)
    assert len(drew) == 1, (
        f"the conformance tree logged {len(drew)} session draws under `make {target}`, "
        f"expected exactly 1 — with none, the tree was never collected at all and the "
        f"assertion above passed on something else (see G11e):\n{output[-2000:]}"
    )
    assert "venue=bed" in drew[0], (
        f"`make {target}` resolved its cells in the wrong venue: {drew[0].strip()!r}. "
        f"The knob it exports ({lane_env}) did not reach "
        f"`tests/conformance/_venue.py`, so this lane is `make conformance` under a "
        f"second name — a green run certifying a loopback sshd"
    )

    kinds = sorted({resolved.kind for resolved in bed_space()})
    assert kinds, "bed_space() reports no kinds (guard misparse?)"
    missing = [kind for kind in kinds if not any(f"[{kind}[" in line for line in selected)]
    assert not missing, (
        f"`make {target}` collected no cell of kind {missing} out of {kinds}, so the "
        f"lane does not cross every host family the bed resolver knows about — which "
        f"is the whole claim this venue makes over `tests/integration/host/`. A "
        f"narrowed cell budget is the usual cause; the lane is exhaustive by default "
        f"for exactly this reason."
    )


# --- The otto_kmodcov toolchain tier (tests/e2e/cov/test_kmodcov_*) ---------------
#
# Two modules carry `kmodcov`: the toolchain matrix (integration + kmodcov)
# rebuilds the kernel-module fixture with each compiler OTTO_KMODCOV_TOOLCHAINS
# names and runs the kmod coverage e2e on the bed per compiler; the kernel
# builds (hostless + kmodcov) build the fixture for every kernel of a
# provisioned set on the dev VM, most of them under docker. Neither can run
# where the compilers, the tree, the bed, docker or the provisioned set are
# absent, and both FAIL there rather than skip — a release must be able to
# trust a green — which is why every catch-all AND every positive resource
# selector must exclude the marker: the matrix carries `integration`, so
# M_UNIX reaches it without `not kmodcov`; the kernel builds carry `hostless`,
# so CI's hostless lane does. `make kmodcov` is the one lane that selects it,
# and `make release` invokes that lane: the tier runs rarely by hand and
# always before a release (the principle stated 2026-09-18).
#
# G12c differs from G8c/G11c on purpose: nothing in CI runs this lane and
# nothing should (no compilers, no bed, no source tree there), so the
# invocation the tier lives by is `make release`'s, and that is what the guard
# looks for.


def test_catchall_lanes_exclude_kmodcov():
    """G12: no default lane may rebuild the kernel-module fixture per compiler."""
    makefile = _makefile_marker_expressions((CHECKOUT_ROOT / "Makefile").read_text())
    nox = _nox_marker_expressions()
    for label, exprs in (("Makefile", makefile), ("noxfile.py", nox)):
        catchall = _catchall(exprs)
        assert catchall, f"no catch-all -m expressions found in {label} (guard misparse?)"
        offenders = [e for e in catchall if "not kmodcov" not in e]
        assert not offenders, (
            f"{label} catch-all lanes missing 'not kmodcov' — each would rebuild the "
            f"kernel-module fixture per compiler on the bed, or cross-build it from "
            f"a kernel source tree, and fail where those are absent: {offenders}"
        )


def test_the_kmodcov_tier_still_has_a_lane():
    """G12b: excluding a tier everywhere and running it nowhere is not a fix."""
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    positive = [e for e in _makefile_marker_expressions(makefile) if "kmodcov" in e.split(" and ")]
    assert positive, (
        "no Makefile lane positively selects `-m kmodcov`, so the tier G12 excludes "
        "from every default lane now runs nowhere"
    )


def test_release_invokes_the_kmodcov_matrix_stage_which_runs_the_lane():
    """G12c: the release blesses this tier through its re-measure stage.

    `make release` invokes `release-kmodcov-matrix`, and that recipe invokes
    the lane that selects the marker — derived at both ends from the
    Makefile's own text, so either may be renamed and the guard follows.
    """
    release = _makefile_recipes().get("release")
    assert release, "no `release:` recipe with a body found in the Makefile (guard misparse?)"
    stage = "release-kmodcov-matrix"
    assert re.search(rf"\$\(MAKE\)\s+{re.escape(stage)}\b(?![-\w])", release), (
        f"`make release` does not invoke `{stage}`"
    )
    missing = _marker_lanes_a_stage_misses(stage, "kmodcov")
    # The nightly lanes carry `kmodcov` and are no release stage: this one target, and in
    # it these two selectors, which `make kmodcov` deselects.
    assert missing == ["kmodcov-nightly"], (
        f"`make {stage}` does not invoke the kmodcov lane(s) {missing}"
    )
    selectors = re.findall(r'-m\s+"([^"]*)"', _makefile_recipes()["kmodcov-nightly"])
    assert selectors == ["kmodcov and kmodcov_stability", "kmodcov and kmodcov_chaos"]
    assert re.findall(r'-m\s+"([^"]*)"', _makefile_recipes()["kmodcov"]) == [
        "kmodcov and not kmodcov_stability and not kmodcov_chaos"
    ]
    assert not re.search(r"\$\(MAKE\)\s+kmodcov\b(?![-\w])", release), (
        "`make release` still invokes `kmodcov` directly beside the matrix stage — one run, not two"
    )


# The lanes every default gate excludes, in the order the release campaign
# runs them. Not the chaos lanes: `chaos` / `chaos-embedded` run in the nightly only
# by owner decision (2026-10-15; the reason sits beside _RELEASE_EXEMPT_LANES
# in test_lane_invariants.py, which also holds the census honest about them).
_CAMPAIGN_LANES = (
    "stability",
    "console-release-bed",
    "dashboard-soak",
    "conformance",
    "busybox",
    "host-record",
)


def _make_invocations(recipe: str) -> "list[str]":
    """The targets a recipe invokes through ``$(MAKE)``, in recipe order."""
    return re.findall(r"\$\(MAKE\)\s+(?:--no-print-directory\s+)?([a-zA-Z0-9_.-]+)", recipe)


def test_release_invokes_the_campaign_which_runs_every_excluded_lane_once():
    """G13: `make release` runs the campaign; the campaign runs each excluded lane once, in order.

    Issue #566: before this stage no stability, chaos, soak, hermetic
    conformance or BusyBox lane ran at release. "Releases lose no tests" is
    the rule; the campaign is its mechanism; the census in
    tests/unit/test_lane_invariants.py is its proof — with one owner
    exemption, the chaos lanes, stated there with its reason (2026-10-15)
    and absent from the campaign by design. COUNT=1 throughout:
    completeness is a selection property; multiplicity belongs to nightly and
    to scripts/stability_campaign.py's opt-in ladder. Propagation (a red lane
    aborts the release) is proved for real in tests/unit/test_make_release_lanes.py.
    """
    recipes = _makefile_recipes()
    release = recipes.get("release")
    assert release, "no `release:` recipe with a body found in the Makefile (guard misparse?)"
    assert "release-campaign" in _make_invocations(release), (
        "`make release` does not invoke `release-campaign`"
    )
    campaign = recipes.get("release-campaign")
    assert campaign, "no `release-campaign:` recipe with a body found in the Makefile"
    assert _make_invocations(campaign) == list(_CAMPAIGN_LANES), _make_invocations(campaign)
    assert re.search(r"\$\(MAKE\)\s+stability\s+COUNT=1\b", campaign), (
        "stability must run at COUNT=1"
    )
    # Arguments of the child make, not a prefix: a caller's `make release-campaign X=...`
    # reaches a child make's X past an environment prefix, never past its own argument.
    assert re.search(
        r"\$\(MAKE\)\s+conformance\s+OTTO_CONFORMANCE_CELLS=all\s+PYTEST_ADDOPTS=(?:\s|$)", campaign
    ), (
        "hermetic conformance must cover EVERY cell at release, unfiltered (the lane's default "
        "samples 8)"
    )


def test_the_release_campaign_runs_after_the_matrices():
    """G13b: the matrices commit, so they follow the functional legs; the campaign holds the bed.

    The single docs build after the matrices and the campaign is pinned in
    tests/unit/test_make_release_lanes.py
    (test_the_release_builds_the_docs_once_after_the_matrices_and_the_campaign).
    """
    order = _make_invocations(_makefile_recipes()["release"])
    for earlier, later in (
        ("nox-release", "release-matrix"),
        ("release-matrix", "release-kmodcov-matrix"),
        ("release-kmodcov-matrix", "release-campaign"),
    ):
        assert order.index(earlier) < order.index(later), (
            f"{earlier} must precede {later}; stages: {order}"
        )


def test_the_release_always_runs_coverage_and_runs_no_duplicate_stage():
    """G13c: `make coverage` always runs, and three stages are gone.

    The cheap stages run ahead of the coverage stage, so a cheap failure
    costs minutes; the preflight's refusals (a changed checkout, another
    interpreter, a command-line variable) come first of all. (The stages main's CI
    proves, the budget-delta's place and the single docs build are pinned in
    tests/unit/test_make_release_lanes.py, not restated here.)

    #566 C2/C4: `nox` (whose 3.10 session repeated `make coverage`'s
    selection) is `nox-release` (3.11 to 3.14 only); `profile` (its 38 checks
    run inside the coverage selection) and the trailing `build` (`wheel-check`
    already builds and checks the wheel that is published) leave. `make coverage`
    runs BEFORE any stage that commits (the matrices) — Q5. Propagation is make's
    own: a red `make coverage` ends the `&&` chain.
    """
    release = _makefile_recipes()["release"]
    order = _make_invocations(release)
    for stage in ("nox", "profile", "build"):
        assert stage not in order, f"`make release` still runs `{stage}`: {order}"
    lines = release.lstrip().split("\n")
    assert lines[0] == "$(call bed_acquire,release)", "the release holds the bed lease throughout"
    assert lines[1].lstrip().startswith("@$(MAKE) release-preflight"), (
        "the preflight must be the release's first command inside the lease"
    )
    assert re.search(r"&& \$\(MAKE\) coverage \\\n", release), (
        "the coverage stage must be a plain `&& $(MAKE) coverage` link of the chain"
    )
    assert "stamp" not in release.lower(), "nothing the release runs may read a coverage stamp"
    # Coverage runs before any stage that commits (Q5).
    assert order.index("coverage") < order.index("release-matrix"), (
        f"coverage must precede release-matrix; stages: {order}"
    )


def _marker_lanes_a_stage_misses(stage: str, marker: str) -> "list[str]":
    """The Makefile lanes selecting *marker* that *stage*'s recipe does not invoke.

    Both ends are derived from the Makefile's own text, so the lane or the stage
    may be renamed and the guard follows.
    """
    lanes = _makefile_targets_selecting(marker)
    assert lanes, f"no Makefile target positively selects `-m {marker}`"
    recipe = _makefile_recipes().get(stage)
    assert recipe, f"no `{stage}:` recipe with a body found in the Makefile"
    return [lane for lane in lanes if lane not in _make_invocations(recipe)]


@pytest.mark.parametrize(
    "marker", ["kmodcov", "kmodcov_stability", "kmodcov_chaos", "release_proof"]
)
def test_no_lane_but_its_own_can_select_a_lane_only_tier(marker: str):
    """G12d: only the lane that asks for a lane-only tier may reach it.

    `kmodcov`: the matrix module carries `integration`, so this keeps `M_UNIX`
    and nox's `tests_unix` honest. Its two nightly lanes' marks: this keeps `make kmodcov`
    off them, and each off the other's tests. `release_proof`: the bed proof carries
    `embedded`, so this keeps `M_EMBEDDED`, coverage-bed and the tips off it.
    """
    offenders = _lanes_reaching_tier_unasked(marker)
    assert not offenders, (
        f"these lanes reach the `{marker}` tier without asking for it: {offenders}. "
        f"Add `not {marker}`."
    )


def test_the_kmodcov_tier_is_visible_to_a_pathless_run():
    """G12e: `make kmodcov` is a path-less `-m kmodcov`; the tier must sit under testpaths."""
    roots = [CHECKOUT_ROOT / p for p in pyproject_testpaths(CHECKOUT_ROOT)]
    directories = _directories_carrying("kmodcov")
    assert directories, "no directory holds a kmodcov-marked module (guard misparse?)"
    invisible = sorted(
        str(d.relative_to(CHECKOUT_ROOT))
        for d in directories
        if not any(root == d or root in d.parents for root in roots)
    )
    assert not invisible, f"{invisible} hold kmodcov-marked tests but lie outside `testpaths`"


def test_a_lane_that_selects_by_path_cannot_reach_the_kmodcov_tier():
    """G12f: a lane with no `-m` at all is judged by the paths it names."""
    testpaths = [CHECKOUT_ROOT / p for p in pyproject_testpaths(CHECKOUT_ROOT)]
    carrying = _modules_carrying("kmodcov")
    assert carrying, "no module carries the kmodcov marker (tier deleted? guard misparse?)"
    surfaces = (
        ("Makefile", _makefile_pytest_invocations((CHECKOUT_ROOT / "Makefile").read_text())),
        ("noxfile.py", _python_pytest_invocations(_NOXFILE)),
    )
    offenders: "list[str]" = []
    for label, invocations in surfaces:
        for tokens in invocations:
            if "-m" in tokens or "--collect-only" in tokens:
                continue
            roots = _selected_roots(tokens) or testpaths
            reached = sorted(
                str(module.relative_to(CHECKOUT_ROOT))
                for module in carrying
                for root in roots
                if root == module or root in module.parents
            )
            if reached:
                argv = " ".join(tokens[tokens.index("pytest") :])
                offenders.append(f"{label}: `{argv}` reaches {reached}")
    assert not offenders, (
        f"these lanes pick their tests by PATH with no `-m` expression, so nothing "
        f"deselects the otto_kmodcov toolchain tier: {offenders}"
    )


def test_the_stability_campaign_spells_no_lane_of_its_own(tmp_path: Path) -> None:
    """Every campaign tier runs a make target or a nox session, never a raw ``pytest``.

    The lane guards in this file and in tests/unit/test_lane_invariants.py
    read ``Makefile`` and ``noxfile.py``. The campaign used to hand-copy two
    soak argvs, and both copies had drifted: path-less (issue #429 — a
    ``--count`` soak with no path multiplies the whole tree), and one widened
    to tiers ``make stability-unix`` excludes. Delegating removed the copies;
    this keeps them removed. If a tier ever needs its own ``pytest`` argv,
    put ``scripts/stability_campaign.py`` back on those guards' surfaces
    rather than relaxing this.
    """
    remedy = "the lane guards no longer read it — delegate to make/nox, or re-add the surface"
    invocations = _python_pytest_invocations(_STABILITY_CAMPAIGN)
    assert not invocations, f"scripts/stability_campaign.py runs pytest {invocations}; {remedy}"
    expressions = _python_marker_expressions(_STABILITY_CAMPAIGN)
    assert not expressions, f"scripts/stability_campaign.py passes -m {expressions}; {remedy}"

    # Positive control: the scanners still SEE the shape the campaign used to
    # spell, so the emptiness above is the file's, not a parser gone blind.
    probe = tmp_path / "campaign_shaped.py"
    probe.write_text(
        'Tier(name="concurrency", argv=["uv", "run", "pytest", "-m", "concurrency"])\n'
    )
    assert _python_pytest_invocations(probe) == [["uv", "run", "pytest", "-m", "concurrency"]]
    assert _python_marker_expressions(probe) == ["concurrency"]


def test_a_bundle_in_a_module_level_block_is_read_and_one_in_a_function_is_not() -> None:
    source = (
        'TOP = ("a",)\n'
        "if True:\n"
        '    IN_IF = (*TOP, "b")\n'
        "try:\n"
        '    IN_TRY = ("c",)\n'
        "except ImportError:\n"
        '    IN_EXCEPT = ("d",)\n'
        "with open('x'):\n"
        '    IN_WITH = ("e",)\n'
        "def f():\n"
        '    IN_FUNCTION = ("z",)\n'
    )
    assert sequence_bundles(ast.parse(source), {}) == {
        "TOP": ["a"],
        "IN_IF": ["a", "b"],
        "IN_TRY": ["c"],
        "IN_EXCEPT": ["d"],
        "IN_WITH": ["e"],
    }


def test_a_function_local_name_never_overwrites_a_module_bundle(tmp_path: Path) -> None:
    """Module bundles come from the module body; a local of the same name is read inside its
    own function only, in the scan and in the shared bundle reader."""
    source = (
        'BUNDLE = ("tests/unit", "-m", "module")\n'
        "def shadows(session):\n"
        '    BUNDLE = ("tests/e2e", "-m", "local")\n'
        '    session.run("pytest", *BUNDLE)\n'
        "def plain(session):\n"
        '    session.run("pytest", *BUNDLE)\n'
    )
    tree = ast.parse(source)
    assert sequence_bundles(tree, {})["BUNDLE"] == ["tests/unit", "-m", "module"]
    probe = tmp_path / "shadow.py"
    probe.write_text(source)
    assert _python_pytest_invocations(probe, scope="plain") == [
        ["pytest", "tests/unit", "-m", "module"]
    ]
    assert _python_pytest_invocations(probe, scope="shadows") == [
        ["pytest", "tests/e2e", "-m", "local"]
    ]
    # unscoped, each function still sees its own view
    assert _python_pytest_invocations(probe) == [
        ["pytest", "tests/e2e", "-m", "local"],
        ["pytest", "tests/unit", "-m", "module"],
    ]


def test_the_invocation_scan_reads_a_bundle_that_unpacks_another_and_a_derived_ignore_list(
    tmp_path: Path,
) -> None:
    """Positive control for the noxfile's two-part unit session: a tuple expanded in a tuple, and
    `--ignore=` flags derived from the directory tuple by a comprehension, read as written.

    A reader that dropped either would see the heavy part with no roots (a path-less run, the
    widest reach there is) and the rest part with no skips (the heavy directories twice).
    """
    probe = tmp_path / "parts.py"
    probe.write_text(
        'DIRS = ("tests/unit/a", "tests/unit/b")\n'
        'SKIPS = tuple(f"--ignore={d}" for d in DIRS)\n'
        "BARE = tuple(d for d in DIRS)\n"
        'HEAVY = (*DIRS, "-m", "not x")\n'
        'REST = ("tests/unit", *SKIPS, "-m", "not x")\n'
        'ODD = tuple(f"{d!r}" for d in DIRS)\n'
        "FILTERED = tuple(d for d in DIRS if d)\n"
        "def heavy(session):\n"
        '    session.run("pytest", *HEAVY, *session.posargs)\n'
        "def rest(session):\n"
        '    session.run("pytest", *REST, *ODD, *FILTERED, *BARE)\n'
    )
    assert _python_pytest_invocations(probe, scope="heavy") == [
        ["pytest", "tests/unit/a", "tests/unit/b", "-m", "not x"]
    ]
    # ODD (a conversion) and FILTERED (an `if`) are shapes the reader refuses: nothing of them
    assert _python_pytest_invocations(probe, scope="rest") == [
        [
            "pytest",
            "tests/unit",
            "--ignore=tests/unit/a",
            "--ignore=tests/unit/b",
            "-m",
            "not x",
            "tests/unit/a",
            "tests/unit/b",
        ]
    ]


# --- Bed proofs (`release_proof`: tests/integration/host/test_console_release_bed.py)
#
# A bed proof is the evidence a fix holds on the real bed (#386: every telnet
# Zephyr guest released through each arm; the bed module's docstring says how
# often), not a soak and not a per-change test. Its own lease-taking target is its only lane, and
# `make release-campaign` invokes it. G12d (parametrized over both lane-only
# tiers) keeps every other lane off it; the guard below keeps it run.


def test_the_release_campaign_runs_every_release_proof_lane():
    """Excluded everywhere must not mean run nowhere: the campaign invokes each bed-proof lane.

    G12d's parametrization keeps every other lane off the tier.
    """
    missing = _marker_lanes_a_stage_misses("release-campaign", "release_proof")
    assert not missing, f"`make release-campaign` does not invoke the bed-proof lane(s) {missing}"


# --- The host-record lane (`host_record_generation`: tests/unit/host_record) ------
#
# tests/unit/host_record/conftest.py marks the generation group at collection, so
# no module spells the marker and the static walks above cannot see it; these
# guards read the lanes instead. Every unit lane reads the committed record and
# deselects generation; the noxfile's `tests_host_record` is the one session that
# selects it, `make host-record` runs that session, and the release campaign
# invokes `make host-record`.


def test_catchall_lanes_exclude_host_record_generation():
    """G14: no default lane may regenerate the host record (minutes per pass)."""
    makefile = _makefile_marker_expressions((CHECKOUT_ROOT / "Makefile").read_text())
    nox = _nox_marker_expressions()
    for label, exprs in (("Makefile", makefile), ("noxfile.py", nox)):
        catchall = _catchall(exprs)
        assert catchall, f"no catch-all -m expressions found in {label} (guard misparse?)"
        offenders = [e for e in catchall if "not host_record_generation" not in e]
        assert not offenders, (
            f"{label} catch-all lanes missing 'not host_record_generation' — each would "
            f"regenerate the host record that its lane already compares: {offenders}"
        )


def test_the_host_record_generation_tier_still_has_a_lane_and_the_release_runs_it():
    """G14b: excluded everywhere must not mean run nowhere."""
    import noxfile

    assert noxfile.HOST_RECORD_ARGS[noxfile.HOST_RECORD_ARGS.index("-m") + 1] == (
        "host_record_generation"
    )
    assert "--no-cov" in noxfile.HOST_RECORD_ARGS
    recipes = _makefile_recipes()
    assert "nox -s tests_host_record" in recipes.get("host-record", ""), (
        "`make host-record` no longer runs the tests_host_record session"
    )
    assert "host-record" in _make_invocations(recipes["release-campaign"]), (
        "`make release-campaign` does not invoke `make host-record`"
    )
