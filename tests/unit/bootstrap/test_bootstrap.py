"""bootstrap(): phases, idempotence, containment framing."""

import os
import pathlib
import textwrap
import types

import pytest

import otto.config.project as config_project
from otto import bootstrap as bs
from tests._fixtures.project_scaffold import make_project


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    """Reset bootstrap's caches around each test.

    What a test's init module registers, providers included, is restored by the
    root conftest's ``_isolate_registries``. That matters here: the D2 check
    reads the provider subscriptions on EVERY ``bootstrap()``, so a provider
    leaked by one test, owned by a project name a later test happens to reuse,
    would fail that later test's bootstrap for a project it never registered
    anything from.
    """
    bs._reset()
    yield
    bs._reset()


def _write_project(tmp_path, *, broken_test: bool = False) -> str:
    files = (
        {"tests/test_broken.py": "def broken(:\n"}  # SyntaxError
        if broken_test
        else {"tests/test_ok.py": "X = 1\n"}
    )
    return str(make_project(tmp_path / "proj", name="proj", tests=["tests"], files=files))


def test_idempotent_single_result(tmp_path, monkeypatch):
    monkeypatch.setenv("OTTOPATH", _write_project(tmp_path))
    first = bs.bootstrap()
    assert first is bs.bootstrap()
    assert first.errors == []
    assert len(first.projects) == 1


def test_bootstrap_never_imports_a_test_file(tmp_path, monkeypatch):
    """No otto code executes a test file outside a pytest session (spec §5.6).

    The project's test file raises a ``SyntaxError`` if it is ever imported, and
    writes a sentinel before that; a completed bootstrap has neither.
    """
    sentinel = tmp_path / "imported"
    body = f"import pathlib\npathlib.Path({str(sentinel)!r}).write_text('x')\ndef broken(:\n"
    project = make_project(
        tmp_path / "proj", name="proj", tests=["tests"], files={"tests/test_broken.py": body}
    )
    monkeypatch.setenv("OTTOPATH", str(project))
    assert bs.bootstrap().errors == []
    assert not sentinel.exists()


def test_discover_runs_no_user_code(tmp_path, monkeypatch):
    monkeypatch.setenv("OTTOPATH", _write_project(tmp_path, broken_test=True))
    discovered = config_project.discover()  # broken test file must NOT explode discovery
    assert len(discovered.projects) == 1
    assert discovered.errors == []  # phase 1 never imports it, so it cannot have failed yet


def _write_bad_toml_project(tmp_path) -> str:
    project = tmp_path / "bad"
    (project / ".otto").mkdir(parents=True)
    settings = project / ".otto" / "settings.toml"
    malformed = "this is [not valid toml\n"
    settings.write_text(malformed)  # scaffold-exempt: malformed TOML IS the subject
    return str(project)


def test_malformed_settings_toml_is_contained_and_framed(tmp_path, monkeypatch):
    good = _write_project(tmp_path)
    bad = _write_bad_toml_project(tmp_path)
    monkeypatch.setenv("OTTOPATH", f"{good}{os.pathsep}{bad}")
    result = bs.bootstrap()
    assert len(result.projects) == 1  # the healthy project still loads
    assert len(result.errors) == 1
    msg = str(result.errors[0])
    assert "failed to load" in msg
    assert "settings.toml" in msg
    assert str(bad) in msg


def test_discover_contains_settings_errors_without_raising(tmp_path, monkeypatch):
    monkeypatch.setenv("OTTOPATH", _write_bad_toml_project(tmp_path))
    discovered = config_project.discover()  # malformed config data must NOT explode discovery
    assert discovered.projects == []
    # The name of this test promises the error is CONTAINED, not merely survived;
    # asserting only `projects == []` passed just as well when nothing was recorded.
    assert len(discovered.errors) == 1
    assert "settings.toml" in str(discovered.errors[0])


def test_invalidate_recovers_from_fixed_project(tmp_path, monkeypatch):
    """The embedder recovery path (todo/bootstrap-discovery-errors-accumulate.md):
    fix the project, invalidate(), re-bootstrap — the stale error is gone because
    errors ride the cached ``DiscoveryResult`` instead of a parallel global."""
    bad = _write_bad_toml_project(tmp_path)
    monkeypatch.setenv("OTTOPATH", bad)
    assert bs.bootstrap().errors
    # Fix the same project in place, then invalidate: recomputed discovery must
    # not carry the prior failure.
    fixed_toml = 'name = "fixed"\nversion = "1.0.0"\n'
    (pathlib.Path(bad) / ".otto" / "settings.toml").write_text(  # scaffold-exempt: in-place repair
        fixed_toml
    )
    bs.invalidate()
    assert bs.bootstrap().errors == []


def test_reset_clears_discovery_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("OTTOPATH", _write_bad_toml_project(tmp_path))
    assert bs.bootstrap().errors
    bs._reset()
    # A re-bootstrap against a now-healthy world must not carry stale errors.
    monkeypatch.setenv("OTTOPATH", _write_project(tmp_path))
    assert bs.bootstrap().errors == []


# The two documented ways a pytest module declines to load, plus the assertion
# flavour. All three raise BaseException subclasses that are NOT Exception, so a
# containment seam filtering on `except Exception` lets them brick every command.
DECLINING_MODULE_BODIES = [
    ("importorskip", "import pytest\npytest.importorskip('otto_no_such_optional_dep')\n"),
    ("skipmodule", "import pytest\npytest.skip('needs a dep', allow_module_level=True)\n"),
    ("failnotrace", "import pytest\npytest.fail('cannot load', pytrace=False)\n"),
]


# Exceptions a containment seam must NEVER swallow. `SyncPhaseInterrupt` is here
# deliberately: it subclasses KeyboardInterrupt precisely so the signal contract
# survives generic handling, and this pins that it still does.
PROPAGATING_BODIES = [
    ("kbint", "raise KeyboardInterrupt()\n", KeyboardInterrupt),
    ("sysexit", "raise SystemExit(3)\n", SystemExit),
    ("genexit", "raise GeneratorExit()\n", GeneratorExit),
    (
        "syncphase",
        "from otto.lifecycle import SyncPhaseInterrupt\nraise SyncPhaseInterrupt(2)\n",
        KeyboardInterrupt,
    ),
]


@pytest.mark.parametrize(("stem", "body", "expected"), PROPAGATING_BODIES)
def test_interrupt_and_exit_still_propagate(tmp_path, monkeypatch, stem, body, expected):
    """Widening the seam must not eat Ctrl-C, process exit, or otto's signal type.

    Containing these would be worse than the bug being fixed: a user pressing
    Ctrl-C while init modules load would see their interrupt turned into a
    framed 'failed to load' line and otto would carry on.
    """
    project = _write_project_with_init_module(tmp_path, f"init{stem}", body)
    monkeypatch.setenv("OTTOPATH", project)
    with pytest.raises(expected):
        bs.bootstrap()


def test_cancelled_error_is_contained_not_propagated(tmp_path, monkeypatch):
    """``asyncio.CancelledError`` is framed, and that omission is deliberate.

    It is absent from ``otto.errors.UNCONTAINABLE`` because it cannot reach a
    seam wrapping a synchronous ``importlib`` call made from the console entry
    before any event loop exists — and naming it would import ``asyncio`` into
    the composition root, which neither ``otto.errors`` nor ``otto.bootstrap``
    pulls today (``tests/unit/import_budget`` measures that surface). A module
    body that raises it is just user code failing. This pins the decision so it
    cannot be quietly reversed in either direction.
    """
    import asyncio

    body = "import asyncio\nraise asyncio.CancelledError()\n"
    project = _write_project_with_init_module(tmp_path, "initcancelled", body)
    monkeypatch.setenv("OTTOPATH", project)
    result = bs.bootstrap()
    assert len(result.errors) == 1
    # Assert the TYPE, not `isinstance(..., BaseException)`: BootstrapError.__init__
    # always assigns a BaseException to __cause__, so the broad form passes for any
    # contained exception and pins nothing.
    assert isinstance(result.errors[0].__cause__, asyncio.CancelledError)


def _write_project_with_init_module(tmp_path, stem: str, body: str) -> str:
    """A project whose single ``init`` module runs *body* — bootstrap's OTHER user-code seam."""
    project = make_project(
        tmp_path / stem,
        name=stem,
        extra=f'libs = ["lib"]\ninit = ["{stem}_init"]\n',
        files={f"lib/{stem}_init.py": textwrap.dedent(body)},
    )
    return str(project)


@pytest.mark.parametrize(("stem", "body"), DECLINING_MODULE_BODIES)
def test_module_level_pytest_outcome_in_init_module_is_contained(tmp_path, monkeypatch, stem, body):
    """A module that DECLINES to load must not traceback out of bootstrap.

    ``settings.toml``'s ``init`` list names user modules that register hosts,
    products and ``@instruction`` commands. ``pytest.importorskip`` is the
    mainstream idiom for an optional dependency, and all three bodies raise
    ``BaseException`` subclasses that are not ``Exception``, so reverting the
    seam to ``except Exception`` would let one such module brick every command.
    """
    project = _write_project_with_init_module(tmp_path, f"init{stem}", body)
    monkeypatch.setenv("OTTOPATH", project)
    try:
        result = bs.bootstrap()
    except BaseException as exc:  # the escape IS the defect under test
        raise AssertionError(
            f"bootstrap() let {type(exc).__name__} escape the init-module seam: {exc!r}"
        ) from exc
    assert len(result.errors) == 1
    assert "failed to load" in str(result.errors[0])


def test_init_module_imports_run_under_the_registering_project_marker(tmp_path, monkeypatch):
    """Phase-2 imports must be attributable to the project whose imports they are.

    Registration seams read ``otto.registry.get_registering_project()`` to record
    WHICH project registered an entry; only bootstrap can tell them, and only
    while the import is on the stack. Observed from inside the init module
    itself — asserting it after ``bootstrap()`` returns would pass just as well
    with the marker never set at all.
    """
    seen = tmp_path / "seen.txt"
    body = f"""
        import pathlib

        from otto.registry import get_registering_project

        pathlib.Path({str(seen)!r}).write_text(repr(get_registering_project()))
    """
    monkeypatch.setenv("OTTOPATH", _write_project_with_init_module(tmp_path, "marked", body))
    result = bs.bootstrap()
    assert result.errors == []
    assert seen.read_text() == "'marked'"
    # And the marker is bootstrap-scoped: nothing after it inherits the name.
    from otto.registry import get_registering_project

    assert get_registering_project() is None


def test_discovery_seam_contains_a_base_exception(tmp_path, monkeypatch):
    """The phase-1 seam is defensive, and defensive code still needs a guard.

    ``Project(root=...)`` only parses TOML today, so nothing naturally raises a
    non-``Exception`` there — which is exactly why reverting it to ``except
    Exception`` was invisible to the suite. Inject one.
    """
    monkeypatch.setenv("OTTOPATH", _write_project(tmp_path))
    import otto.config.project as project_mod

    def _raise_skipped(*_a, **_k):
        pytest.skip("simulated declining project", allow_module_level=True)

    monkeypatch.setattr(project_mod, "Project", _raise_skipped)
    try:
        discovered = config_project.discover()
    except BaseException as exc:  # the escape IS the defect under test
        raise AssertionError(
            f"discover() let {type(exc).__name__} escape the phase-1 seam: {exc!r}"
        ) from exc
    assert discovered.projects == []
    assert len(discovered.errors) == 1
    assert "settings.toml" in str(discovered.errors[0])


def test_composition_root_does_not_import_asyncio():
    """The reason ``CancelledError`` is not in ``UNCONTAINABLE`` — pinned, not asserted in prose."""
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-c", "import otto.bootstrap, sys; print('asyncio' in sys.modules)"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "False", (
        "otto.bootstrap now pulls asyncio; the import-budget argument in "
        "otto.errors.UNCONTAINABLE's docstring is stale — revisit whether "
        "asyncio.CancelledError should be listed."
    )


# --- D2: a project that registers providers must declare the labs it applies to ---


def _write_provider_project(
    tmp_path, stem: str, *, project_toml: str = "", seam: str = "product"
) -> str:
    """A project whose init module registers a real provider on *seam*, plus *project* TOML.

    The registration goes through ``register_*_provider`` rather than poking the
    module-level list, because the owner name D2 reads is captured THERE, from
    the ``registering_project`` marker bootstrap sets around the init import. A
    fixture appending to the list directly would carry ``None`` for the owner
    and every check below would pass vacuously.
    """
    register = {
        "product": "from otto.host.product import register_product_provider as register",
        "dev_tool": "from otto.host.dev_tool import register_dev_tool_provider as register",
    }[seam]
    project = make_project(
        tmp_path / stem,
        name=stem,
        extra=f'libs = ["lib"]\ninit = ["{stem}_init"]\n' + textwrap.dedent(project_toml),
        files={f"lib/{stem}_init.py": f"{register}\n\nregister(lambda host: [])\n"},
    )
    return str(project)


def _assert_names_the_missing_declaration(msg: str, stem: str) -> None:
    """The refusal must name the project AND spell the escape hatch verbatim."""
    assert stem in msg  # which project — a fleet has a dozen
    assert "lab_patterns" in msg
    assert "[project]" in msg
    assert 'lab_patterns = [".*"]' in msg  # the explicit match-all, copy-pasteable


def test_provider_registering_project_without_lab_patterns_fails_bootstrap(tmp_path, monkeypatch):
    """D2: registering a provider makes ``[project] lab_patterns`` mandatory."""
    monkeypatch.setenv("OTTOPATH", _write_provider_project(tmp_path, "provnolabs"))
    with pytest.raises(bs.BootstrapError) as exc:
        bs.bootstrap()
    _assert_names_the_missing_declaration(str(exc.value), "provnolabs")
    # And the refusal is not a one-shot: a second call must not find a cached
    # success left behind by the raising one.
    with pytest.raises(bs.BootstrapError):
        bs.bootstrap()


def test_provider_project_with_lab_patterns_bootstraps(tmp_path, monkeypatch):
    """The declared case is the whole point — and the fixture really does register."""
    project = _write_provider_project(
        tmp_path, "provlabs", project_toml='\n[project]\nlab_patterns = [".*"]\n'
    )
    monkeypatch.setenv("OTTOPATH", project)
    result = bs.bootstrap()
    assert result.errors == []
    assert [r.name for r in result.projects] == ["provlabs"]
    # Without this the negative tests would pass just as well against a fixture
    # whose init module registered nothing at all.
    from otto.host.product import registered_product_providers

    assert "provlabs" in {owner for _, owner in registered_product_providers()}


def test_provider_owner_check_reads_the_subscription():
    """D2 reads provider owners from the subscription, judged over the projects that ran."""
    from types import SimpleNamespace

    from otto.host.product import register_product_provider
    from otto.registry import registering_project

    ghost = SimpleNamespace(
        name="ghost",
        root="/nowhere/ghost",
        project_scope=None,
        declared_products=[],
        declared_dev_tools=[],
    )
    with registering_project("ghost"):
        register_product_provider(lambda host: [])
    # The positive control: once ghost is among the projects that ran, its
    # provider makes it owe a [project] declaration it does not have.
    with pytest.raises(bs.ProjectScopeError, match="ghost"):
        bs._check_providing_projects_declare_scope([ghost], [ghost])
    # Absent from ordered_projects, its provider's owner is ignored.
    bs._check_providing_projects_declare_scope([ghost], [])


def test_providerless_project_needs_no_declaration(tmp_path, monkeypatch):
    """A project that registers no provider owes no ``[project]`` block."""
    monkeypatch.setenv("OTTOPATH", _write_project(tmp_path))
    assert bs.bootstrap().errors == []


# An explicitly empty declaration is the SAME defect as a missing one: both
# compile to a scope that fullmatches no lab, so the providers are dead code.
EMPTY_LAB_SCOPES = [
    ("emptylablist", "\n[project]\nlab_patterns = []\n"),
    ("nolabkey", '\n[project]\nhost_patterns = [".*"]\n'),
]


@pytest.mark.parametrize(
    ("stem", "project"), EMPTY_LAB_SCOPES, ids=[stem for stem, _ in EMPTY_LAB_SCOPES]
)
def test_explicitly_empty_lab_scope_fails_like_a_missing_one(tmp_path, monkeypatch, stem, project):
    """``lab_patterns = []`` (and a ``[project]`` without the key) must refuse too."""
    monkeypatch.setenv("OTTOPATH", _write_provider_project(tmp_path, stem, project_toml=project))
    with pytest.raises(bs.BootstrapError) as exc:
        bs.bootstrap()
    _assert_names_the_missing_declaration(str(exc.value), stem)


def test_provider_project_with_empty_host_patterns_fails(tmp_path, monkeypatch):
    """``host_patterns = []`` admits no host — distinct from the ``[".*"]`` default."""
    project = '\n[project]\nlab_patterns = [".*"]\nhost_patterns = []\n'
    monkeypatch.setenv(
        "OTTOPATH", _write_provider_project(tmp_path, "emptyhosts", project_toml=project)
    )
    with pytest.raises(bs.BootstrapError) as exc:
        bs.bootstrap()
    msg = str(exc.value)
    assert "emptyhosts" in msg
    assert "host_patterns" in msg  # the axis at fault, not the lab one


def test_dev_tool_provider_project_needs_lab_patterns_too(tmp_path, monkeypatch):
    """The dev-tool registry is a SEPARATE list — a check reading only products passes above."""
    monkeypatch.setenv(
        "OTTOPATH", _write_provider_project(tmp_path, "devtoolrepo", seam="dev_tool")
    )
    with pytest.raises(bs.BootstrapError) as exc:
        bs.bootstrap()
    _assert_names_the_missing_declaration(str(exc.value), "devtoolrepo")


def _write_declaring_project(
    tmp_path, stem: str, *, project_toml: str = "", seam: str = "products"
) -> str:
    """A project with one ``[[products]]``/``[[dev_tools]]`` entry, plus *project* TOML.

    Unlike :func:`_write_provider_project`, no init module is needed:
    ``declared_products``/``declared_dev_tools`` are populated straight from
    ``Project.parse_settings`` (settings parse alone), so a bare TOML array is
    enough to trip D2 on the declarative seam.
    """
    entry = f'[[{seam}]]\nname = "{stem}-entry"\nkind = "noop"\n'
    project = make_project(tmp_path / stem, name=stem, extra=entry + textwrap.dedent(project_toml))
    return str(project)


def test_declaring_project_without_lab_patterns_fails_bootstrap(tmp_path, monkeypatch):
    """D2 parity: a project with ``[[products]]`` entries but no ``[project]`` must fail too."""
    monkeypatch.setenv("OTTOPATH", _write_declaring_project(tmp_path, "declnolabs"))
    with pytest.raises(bs.BootstrapError) as exc:
        bs.bootstrap()
    _assert_names_the_missing_declaration(str(exc.value), "declnolabs")
    with pytest.raises(bs.BootstrapError):
        bs.bootstrap()


def test_declaring_project_with_lab_patterns_bootstraps(tmp_path, monkeypatch):
    """The declared case, WITH ``[project]``, must bootstrap clean."""
    project = _write_declaring_project(
        tmp_path, "decllabs", project_toml='\n[project]\nlab_patterns = [".*"]\n'
    )
    monkeypatch.setenv("OTTOPATH", project)
    result = bs.bootstrap()
    assert result.errors == []
    assert [r.name for r in result.projects] == ["decllabs"]


def test_dev_tools_declaring_project_without_lab_patterns_fails_bootstrap(tmp_path, monkeypatch):
    """The dev_tools array is a separate list from products — cover it too."""
    monkeypatch.setenv(
        "OTTOPATH", _write_declaring_project(tmp_path, "devtdeclnolabs", seam="dev_tools")
    )
    with pytest.raises(bs.BootstrapError) as exc:
        bs.bootstrap()
    _assert_names_the_missing_declaration(str(exc.value), "devtdeclnolabs")


def test_dependency_skipped_declaring_project_is_excused_and_contributes_nothing(
    tmp_path, monkeypatch
):
    """A dependency-skipped project's declared entries neither gate nor apply.

    Its `[[products]]` array was parsed in phase 1, but `declared_for_host`
    filters skipped projects out at collection (Chris, 2026-09-02) — entries that
    can never apply owe no `[project]` scope, and the missing dependency has
    already surfaced as its own finding; refusing bootstrap over scope on top
    would bury the real problem. Both directions pinned: bootstrap does not
    raise, and the skipped project's entries do not collect.
    """
    from otto.declared import declared_for_host

    entry = '[[products]]\nname = "declskipped-entry"\nkind = "noop"\n'
    project = make_project(
        tmp_path / "declskipped",
        name="declskipped",
        extra=entry + '[dependencies]\nrequired = ["ghost"]\n',
    )
    monkeypatch.setenv("OTTOPATH", str(project))
    result = bs.bootstrap()
    assert any("ghost" in str(e) for e in result.errors)  # the real finding
    assert [r.name for r in result.ordered_projects] == []  # the project was skipped
    host = types.SimpleNamespace(id="h1", source_lab="")
    assert declared_for_host(host, "declared_products") == []


def test_providerless_project_may_declare_an_empty_scope(tmp_path, monkeypatch):
    """The check is gated on what a project REGISTERED, never on the shape of its config.

    A project with no providers is free to scope itself to nothing — that is a project
    saying "none of these labs are mine", which costs nobody anything.
    """
    project = make_project(
        tmp_path / "quiet",
        name="quiet",
        extra="[project]\nlab_patterns = []\nhost_patterns = []\n",
    )
    monkeypatch.setenv("OTTOPATH", str(project))
    assert bs.bootstrap().errors == []


# ── reentrance: the import phase can land back in bootstrap() ─────────────


def _reentrant_project(tmp_path, body: str) -> str:
    """A project whose init module runs *body* while bootstrap imports it."""
    return str(
        make_project(
            tmp_path / "proj",
            name="proj",
            extra='init = ["reenter"]\nlibs = ["pylib"]\n',
            files={"pylib/reenter.py": textwrap.dedent(body)},
        )
    )


def test_an_init_module_that_reenters_gets_the_settled_projects(tmp_path, monkeypatch):
    """A project init calling ``get_projects()`` is answered, not recursed.

    The import phase runs USER code, and user code reaching
    ``otto.bootstrap.get_projects()`` re-enters composition with no complete
    result published yet — directly, or by way of a stamped host whose product
    providers consult ``scope_for_project``. Discovery and the dependency pass
    are already done by then, so the honest answer is the project list the outer
    call is about to publish.
    """
    monkeypatch.setenv(
        "OTTOPATH",
        _reentrant_project(
            tmp_path,
            """
            from otto.bootstrap import get_projects

            SEEN = [r.name for r in get_projects()]
            """,
        ),
    )

    result = bs.bootstrap()

    import reenter  # the init module, imported by the bootstrap above

    assert reenter.SEEN == ["proj"]  # the settled list, not an empty degraded one
    assert [r.name for r in result.projects] == ["proj"]


def test_a_host_built_mid_bootstrap_gets_its_declared_entries(tmp_path, monkeypatch):
    """End-to-end pin of the non-forcing probe's in-progress half.

    An init module that builds a host runs INSIDE bootstrap's phase-2 import
    window (the catalog holds an in-progress result and no complete one yet).
    The factory chokepoint applies declared entries there via
    `declared_for_host`, whose probe must answer "bootstrapped" mid-window — a
    probe that only counted the complete result would silently drop declared
    entries for exactly these hosts while code providers still applied. This is
    the one test that exercises the consumer from inside the initialization
    window rather than around it.
    """
    body = """
    from otto.host.element import Element
    from otto.host.factory import create_host_from_dict

    _host = create_host_from_dict(
        {
            "os_type": "unix",
            "ip": "10.0.0.9",
            "creds": [{"login": "admin", "password": "admin"}],
        },
        lab_name="bench",
        element=Element(name="probe-box"),
    )
    PRODUCTS = [(p.name, p.owner) for p in _host.products]
    DEV_TOOLS = [(t.name, t.owner) for t in _host.dev_tools]
    """
    settings = textwrap.dedent("""\
        init = ["declmid_init"]
        libs = ["pylib"]

        [project]
        lab_patterns = [".*"]

        [[products]]
        name = "fw"
        kind = "shell"
        artifact = "build/fw.bin"

        [[dev_tools]]
        name = "probe"
        kind = "shell"
        artifact = "tools/probe.sh"
        """)
    project = make_project(
        tmp_path / "declmid",
        name="declmid",
        extra=settings,
        files={"pylib/declmid_init.py": textwrap.dedent(body)},
    )
    monkeypatch.setenv("OTTOPATH", str(project))

    result = bs.bootstrap()

    assert result.errors == []
    import declmid_init  # the init module, imported by the bootstrap above

    assert declmid_init.PRODUCTS == [("fw", "declmid")]
    assert declmid_init.DEV_TOOLS == [("probe", "declmid")]


def test_reentrance_does_not_compose_the_root_twice(tmp_path, monkeypatch):
    """The re-entrant call must NOT run a second, nested composition root.

    Nesting is not merely wasteful: the inner pass publishes a complete result from a
    world whose init modules are still half-imported, and every consumer that
    asks between then and the outer call's own assignment reads that half-built
    answer. Counting the dependency pass is the discriminator — a nested root
    resolves dependencies again, an answered one does not.
    """
    from otto.config import dependencies as deps_mod

    calls = []
    real = deps_mod.resolve_dependencies

    def _counting(projects, refused=None):
        calls.append([r.name for r in projects])
        return real(projects, refused=refused)

    monkeypatch.setattr(deps_mod, "resolve_dependencies", _counting)
    monkeypatch.setenv(
        "OTTOPATH",
        _reentrant_project(
            tmp_path,
            """
            from otto.bootstrap import get_projects

            SEEN = [r.name for r in get_projects()]
            """,
        ),
    )

    bs.bootstrap()

    assert calls == [["proj"]]  # exactly once — the re-entrant call was answered


def test_a_raising_bootstrap_leaves_no_partial_view_behind(tmp_path, monkeypatch):
    """A bootstrap that dies must not leave its in-progress view standing.

    D2's refusal and any uncontainable init failure raise straight out of the
    import phase. If the partial survived, the NEXT ``bootstrap()`` would read
    a half-built answer and report success for a run that never finished.
    """
    monkeypatch.setenv(
        "OTTOPATH",
        _reentrant_project(
            tmp_path,
            """
            raise KeyboardInterrupt("uncontainable: not a project bug")
            """,
        ),
    )

    with pytest.raises(KeyboardInterrupt):
        bs.bootstrap()

    from otto import declared

    assert declared._composition.in_progress is None  # the in-progress view was withdrawn
    assert declared._composition.result is None  # nothing was published


# ── the catalog: what the root publishes into otto.declared ───────────────


def test_a_completed_bootstrap_publishes_its_result(tmp_path, monkeypatch):
    """The complete result is what ``otto.declared``'s readers take; the in-progress one goes."""
    from otto import declared

    monkeypatch.setenv("OTTOPATH", _write_project(tmp_path))
    result = bs.bootstrap()
    assert declared._composition.result is result
    assert declared._composition.in_progress is None


def test_invalidate_withdraws_the_catalog_and_keeps_the_initiator(tmp_path, monkeypatch):
    from otto import declared

    monkeypatch.setenv("OTTOPATH", _write_project(tmp_path))
    bs.bootstrap()
    bs.invalidate()
    assert declared._composition.result is None
    assert declared._composition.in_progress is None
    assert declared._composition.initiator is bs._initiate


def test_the_initiator_runs_the_patched_bootstrap(monkeypatch):
    """The initiator looks ``bootstrap`` up when called, so a patch of the root reaches it."""
    sentinel = bs.BootstrapResult(env=None, projects=[])
    monkeypatch.setattr(bs, "bootstrap", lambda: sentinel)
    assert bs._initiate() is sentinel


def test_importing_the_root_installs_the_initiator_and_composes_nothing():
    """A fresh interpreter: importing ``otto.bootstrap`` fills the slot and runs no discovery.

    Discovery builds each project with ``otto.config.project``, so a root import that ran it
    would have loaded that module.
    """
    import subprocess
    import sys

    probe = (
        "import sys, otto.bootstrap as bs, otto.declared as d; "
        "print(d._composition.initiator is bs._initiate, "
        "d._composition.result is None, 'otto.config.project' not in sys.modules)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["True", "True", "True"]


# ── is_bootstrapped(): mid-bootstrap counts as bootstrapped ───────────────


def test_is_bootstrapped_true_mid_bootstrap(tmp_path, monkeypatch):
    """The phase-2 re-entrant window (an in-progress result published, no complete one yet)
    must read as bootstrapped: `get_projects()` already answers correctly and
    for free there (the re-entrant branch returns the in-progress result, whose
    `projects`/`ordered_projects` are final by then), so a host built by an init
    module mid-bootstrap must not have its declared entries silently dropped
    while its providers still apply.
    """
    monkeypatch.setenv(
        "OTTOPATH",
        _reentrant_project(
            tmp_path,
            """
            from otto.bootstrap import is_bootstrapped

            INSIDE = is_bootstrapped()
            """,
        ),
    )

    bs.bootstrap()

    import reenter  # the init module, imported by the bootstrap above

    assert reenter.INSIDE is True


def test_is_bootstrapped_false_before_any_call():
    """Only a process that has not started bootstrap at all collects nothing."""
    assert bs.is_bootstrapped() is False


# ── the composition lifecycle, through public routes (spec 2026-10-11 placement-and-phases §3.9)
# These hold, unchanged, on both sides of the composed state's move below the root:
# they read and drive it only through what a user can call.


def _counted_passes(monkeypatch) -> "list[list[str]]":
    """Count compositions: each runs the dependency pass exactly once."""
    from otto.config import dependencies as deps_mod

    calls: "list[list[str]]" = []
    real = deps_mod.resolve_dependencies

    def _counting(projects, refused=None):
        calls.append([r.name for r in projects])
        return real(projects, refused=refused)

    monkeypatch.setattr(deps_mod, "resolve_dependencies", _counting)
    return calls


def _lifecycle_project(tmp_path, inits: "dict[str, str]", extra: str = "") -> str:
    """A project named ``life`` whose init modules, in order, run the given bodies."""
    names = ", ".join(f'"{stem}"' for stem in inits)
    return str(
        make_project(
            tmp_path / "life",
            name="life",
            extra=f'init = [{names}]\nlibs = ["pylib"]\n' + extra,
            files={f"pylib/{stem}.py": textwrap.dedent(body) for stem, body in inits.items()},
        )
    )


def test_lifecycle_a_reentrant_init_reads_the_result_being_built(tmp_path, monkeypatch):
    """Reentrant init: final projects and ordered projects, the outer call's own errors list.

    ``life`` is discovered first and requires ``base``, so the dependency order is
    the reverse of the discovery order and each reader must answer its own list.
    A later init module's contained failure lands in the list the earlier one
    holds, so a nested composition (an errors list of its own) cannot pass.
    """
    calls = _counted_passes(monkeypatch)
    base = make_project(tmp_path / "base", name="base")
    life = _lifecycle_project(
        tmp_path,
        {
            "life_reader": """
            from otto.bootstrap import (
                bootstrap,
                get_ordered_projects,
                get_projects,
                is_bootstrapped,
            )

            BUILDING = bootstrap()
            SEEN = [
                [r.name for r in get_projects()],
                [r.name for r in get_ordered_projects()],
                [r.name for r in BUILDING.ordered_projects],
                is_bootstrapped(),
                len(BUILDING.errors),
            ]
            """,
            "life_boom": """
            raise ValueError("a later init fails, contained")
            """,
        },
        extra='\n[dependencies]\nrequired = ["base"]\n',
    )
    monkeypatch.setenv("OTTOPATH", f"{life}{os.pathsep}{base}")

    result = bs.bootstrap()

    import life_reader  # imported by the bootstrap above

    discovered = ["life", "base"]
    ordered = ["base", "life"]
    assert [discovered, ordered, ordered, True, 0] == life_reader.SEEN
    assert life_reader.BUILDING.errors is result.errors
    assert any("a later init fails, contained" in str(e) for e in life_reader.BUILDING.errors)
    assert calls == [discovered]
    assert [r.name for r in bs.get_projects()] == discovered
    assert [r.name for r in bs.get_ordered_projects()] == ordered


def test_lifecycle_a_failed_composition_fails_the_same_way_again(tmp_path, monkeypatch):
    """Failed composition, then retry: nothing published, and the retry composes and fails again.

    The init is never repaired: the second read must run composition again
    (a second dependency pass) and raise the same exception.
    """
    calls = _counted_passes(monkeypatch)
    monkeypatch.setenv(
        "OTTOPATH",
        _lifecycle_project(tmp_path, {"life_fatal": 'raise KeyboardInterrupt("uncontainable")\n'}),
    )

    with pytest.raises(KeyboardInterrupt) as first:
        bs.bootstrap()
    assert bs.is_bootstrapped() is False

    with pytest.raises(KeyboardInterrupt) as second:
        bs.get_projects()
    assert bs.is_bootstrapped() is False

    assert [type(first.value), str(first.value)] == [type(second.value), str(second.value)]
    assert calls == [["life"], ["life"]]


def test_lifecycle_a_refused_composition_admits_in_scope_for_project(tmp_path, monkeypatch):
    """The providing-project refusal publishes nothing; the scope lookup admits and recomposes."""
    from otto.declared import scope_for_project

    calls = _counted_passes(monkeypatch)
    monkeypatch.setenv("OTTOPATH", _write_provider_project(tmp_path, "provlife"))

    with pytest.raises(bs.BootstrapError) as first:
        bs.bootstrap()
    assert bs.is_bootstrapped() is False

    assert scope_for_project("provlife") is None  # composition failed again: the gate admits
    assert bs.is_bootstrapped() is False

    with pytest.raises(bs.BootstrapError) as third:
        bs.bootstrap()
    assert str(third.value) == str(first.value)
    assert calls == [["provlife"], ["provlife"], ["provlife"]]


def test_lifecycle_invalidate_withdraws_the_result_and_the_next_read_recomposes(
    tmp_path, monkeypatch
):
    """Invalidation: nothing published after it, and the kept initiator composes again."""
    from otto.declared import scope_for_project

    calls = _counted_passes(monkeypatch)
    monkeypatch.setenv("OTTOPATH", _lifecycle_project(tmp_path, {"life_plain": "X = 1\n"}))
    first = bs.bootstrap()
    assert bs.is_bootstrapped() is True

    bs.invalidate()
    assert bs.is_bootstrapped() is False

    scope_for_project("life")  # a read below the root composes through the kept initiator
    assert bs.is_bootstrapped() is True
    second = bs.bootstrap()
    assert second is not first
    assert [r.name for r in second.projects] == ["life"]
    assert calls == [["life"], ["life"]]


# ── [os_profiles]: a bad table is contained per project, after init ──────────


def _profile_project(tmp_path, name: str, table: str = "", *, required: str = "") -> str:
    deps = f'[dependencies]\nrequired = ["{required}"]\n\n' if required else ""
    return str(make_project(tmp_path / name, name=name, extra=deps + table))


_BAD_TABLE = '[os_profiles.broken]\nbase = "windows"\n'


def test_a_bad_os_profiles_table_is_contained_naming_the_project_and_the_table(
    tmp_path, monkeypatch
):
    bad = _profile_project(tmp_path, "proj-a", _BAD_TABLE)
    good = _profile_project(tmp_path, "proj-b", '[os_profiles.fine]\nbase = "unix"\n')
    monkeypatch.setenv("OTTOPATH", f"{bad}{os.pathsep}{good}")
    result = bs.bootstrap()  # does not raise
    assert [project.name for project in result.projects] == ["proj-a", "proj-b"]  # still discovered
    # Kept in the dependency order, as a project whose init failed is.
    assert [project.name for project in result.ordered_projects] == ["proj-a", "proj-b"]
    (err,) = result.errors
    assert err.root == pathlib.Path(bad)
    assert "[os_profiles.broken] in project 'proj-a'" in str(err)
    assert "register_os_profile" not in str(err)


def test_a_dependency_skipped_project_s_malformed_table_is_still_reported(tmp_path, monkeypatch):
    """A table's shape is the settings parse's to check, skipped project or not."""
    skipped = _profile_project(
        tmp_path, "proj-a", "[os_profiles.broken]\nbase = 5\n", required="ghost"
    )
    monkeypatch.setenv("OTTOPATH", skipped)
    result = bs.bootstrap()
    assert result.ordered_projects == []
    (err,) = result.errors
    assert err.root == pathlib.Path(skipped)
    assert "os_profiles.broken.base" in str(err)


def test_a_dependency_skipped_project_s_tables_are_not_judged_by_meaning(tmp_path, monkeypatch):
    """Its init never ran, so a base it may register is not its error: the skip is its only one."""
    skipped = _profile_project(tmp_path, "proj-a", _BAD_TABLE, required="ghost")
    monkeypatch.setenv("OTTOPATH", skipped)
    result = bs.bootstrap()
    assert result.ordered_projects == []
    (err,) = result.errors
    assert "dependency 'ghost' is not satisfied" in str(err)


def test_a_command_not_involving_the_broken_project_still_runs(tmp_path):
    """The real CLI: root help with a bad table in one of two projects exits 0."""
    import os
    import subprocess
    import sys

    bad = _profile_project(tmp_path, "proj-a", _BAD_TABLE)
    good = _profile_project(tmp_path, "proj-b")
    env = {
        **os.environ,
        "OTTOPATH": f"{bad}{os.pathsep}{good}",
        "OTTO_HOME": str(tmp_path / "home"),
        "OTTO_XDIR": str(tmp_path / "xdir"),
    }
    done = subprocess.run(
        [sys.executable, "-m", "otto", "--help"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]


def _scoped(lab: str) -> str:
    return f'[project]\nlab_patterns = ["{lab}"]\nhost_patterns = [".*"]\n\n'


def test_a_bad_table_does_not_excuse_an_unscoped_provider_from_d2(tmp_path, monkeypatch):
    """D2 still judges a project whose table is bad: its init ran and registered a provider."""
    project = _write_provider_project(tmp_path, "provbadtable", project_toml=_BAD_TABLE)
    monkeypatch.setenv("OTTOPATH", project)
    with pytest.raises(bs.ProjectScopeError) as exc:
        bs.bootstrap()
    _assert_names_the_missing_declaration(str(exc.value), "provbadtable")


def _dependent_pair(root, broken_project: str, monkeypatch) -> "types.SimpleNamespace":
    """Bootstrap *broken_project* (named proj-a) and proj-c, which requires it."""
    bs._reset()
    c = _profile_project(root, "proj-c", required="proj-a")
    monkeypatch.setenv("OTTOPATH", f"{broken_project}{os.pathsep}{c}")
    result = bs.bootstrap()
    return types.SimpleNamespace(
        ordered=[project.name for project in result.ordered_projects],
        failing=sorted(pathlib.Path(e.root).name for e in result.errors),
    )


def test_a_dependent_of_a_bad_table_project_behaves_as_with_a_failed_init(tmp_path, monkeypatch):
    """A bad table is the dependency's load error, exactly as a failed init module is."""
    table_root, init_root = tmp_path / "table", tmp_path / "init"
    bad_table = _dependent_pair(
        table_root, _profile_project(table_root, "proj-a", _BAD_TABLE), monkeypatch
    )
    failed_init = _dependent_pair(
        init_root,
        str(
            make_project(
                init_root / "proj-a",
                name="proj-a",
                extra='libs = ["lib"]\ninit = ["project_a_fails"]\n',
                files={"lib/project_a_fails.py": "raise RuntimeError('init failed')\n"},
            )
        ),
        monkeypatch,
    )
    assert failed_init.ordered == ["proj-a", "proj-c"]
    assert failed_init.failing == ["proj-a"]
    assert bad_table == failed_init


def _scoped_pair(tmp_path, monkeypatch):
    bad = _profile_project(tmp_path, "proj-a", _scoped("lab-a") + _BAD_TABLE)
    good = _profile_project(tmp_path, "proj-b", _scoped(".*"))
    monkeypatch.setenv("OTTOPATH", f"{bad}{os.pathsep}{good}")
    return bs.bootstrap()


def test_a_run_not_using_the_bad_table_project_proceeds_with_a_warning(tmp_path, monkeypatch):
    from otto.session.projects import check_projects, select_projects

    result = _scoped_pair(tmp_path, monkeypatch)
    # Kept ordered, as a project whose init failed is: D2 and the dependency
    # order still see it.
    assert [project.name for project in result.ordered_projects] == ["proj-a", "proj-b"]
    check = check_projects(
        result=result,
        labs=["lab-b"],
        selection=select_projects(projects=result.projects, include=[], exclude=[]),
    )
    (demoted,) = check.demoted
    assert demoted.name == "proj-a"
    assert demoted.reason == "out_of_scope"
    assert "[os_profiles.broken] in project 'proj-a'" in str(demoted.error)


def test_a_run_using_the_bad_table_project_fails_loudly(tmp_path, monkeypatch):
    from otto.session.projects import ProjectLoadError, check_projects, select_projects

    result = _scoped_pair(tmp_path, monkeypatch)
    with pytest.raises(ProjectLoadError) as exc:
        check_projects(
            result=result,
            labs=["lab-a"],
            selection=select_projects(projects=result.projects, include=[], exclude=[]),
        )
    assert "[os_profiles.broken] in project 'proj-a'" in str(exc.value)


# ── [os_profiles] over a host class registered by reference ─────────────────


def _ref_class_project(tmp_path, name: str, init_body: str, table: str = "") -> str:
    """A project whose init module ``<name>_init`` runs *init_body*, with settings *table*."""
    module = f"{name.replace('-', '_')}_init"
    return str(
        make_project(
            tmp_path / name,
            name=name,
            extra=f'libs = ["lib"]\ninit = ["{module}"]\n\n{table}',
            files={f"lib/{module}.py": textwrap.dedent(init_body)},
        )
    )


_MISSING_MODULE_CLASS = """\
    from otto.host.os_profile import register_host_class
    from otto.registry import Ref

    register_host_class(
        "plugin-host",
        Ref(target="plugin_hosts_missing:PluginHost"),
        spec=Ref(target="plugin_hosts_missing:PluginSpec"),
    )
"""

_ALPHA_OVER_PLUGIN_HOST = '[os_profiles.alpha]\nbase = "plugin-host"\n'


def test_a_table_over_a_class_whose_module_is_missing_is_contained(tmp_path, monkeypatch):
    """The class's import fails at the table check: that project's error, never a crash."""
    project = _ref_class_project(
        tmp_path, "project-ref", _MISSING_MODULE_CLASS, _ALPHA_OVER_PLUGIN_HOST
    )
    monkeypatch.setenv("OTTOPATH", project)
    result = bs.bootstrap()  # does not raise
    (err,) = result.errors
    assert err.root == pathlib.Path(project)
    text = str(err)
    assert "[os_profiles.alpha] in project 'project-ref'" in text
    assert "base 'plugin-host' (host class registered by project_ref_init)" in text
    assert "resolution failed: ModuleNotFoundError" in text
    assert "plugin_hosts_missing" in text


def test_a_ref_class_s_bad_own_profile_names_its_registering_module(tmp_path, monkeypatch):
    """The class's own defaults are checked when it resolves; the error names who registered it.

    The table that triggered the resolution belongs to another project, so naming
    only that table would send its author after a typo that is not theirs.
    """
    owner = _ref_class_project(
        tmp_path,
        "project-owner",
        """\
        from otto.host.os_profile import ProfileFields, register_host_class
        from otto.registry import FrozenMap, Ref

        register_host_class(
            "typo-host",
            Ref(target="otto.host.unix_host:UnixHost"),
            spec=Ref(target="otto.host.specs:UnixHostSpec"),
            profile=ProfileFields(defaults=FrozenMap(mapping={"not_a_field": 1})),
        )
        """,
    )
    user = _profile_project(tmp_path, "project-user", '[os_profiles.alpha]\nbase = "typo-host"\n')
    monkeypatch.setenv("OTTOPATH", f"{owner}{os.pathsep}{user}")
    result = bs.bootstrap()
    (err,) = result.errors
    text = str(err)
    assert "[os_profiles.alpha] in project 'project-user'" in text
    assert "base 'typo-host' (host class registered by project_owner_init)" in text
    assert "unknown default field(s)" in text


# ── A composition that stops after discovery (CommandSpec.init_free) ─────────


def _sentinel_project(tmp_path, body: str = "") -> "tuple[str, pathlib.Path]":
    """A project whose init module writes a sentinel when imported, then runs *body*."""
    sentinel = tmp_path / "init-imported"
    init = f"import pathlib\npathlib.Path({str(sentinel)!r}).write_text('x')\n{body}"
    return _write_project_with_init_module(tmp_path, "staged", init), sentinel


def test_a_composition_without_registration_imports_no_init_module(tmp_path, monkeypatch):
    """``discover_only`` stops after the dependency pass and publishes what it found."""
    from otto import declared

    project, sentinel = _sentinel_project(tmp_path)
    monkeypatch.setenv("OTTOPATH", project)

    result = bs.discover_only()

    assert not sentinel.exists()
    assert [p.name for p in result.projects] == ["staged"]
    assert [p.name for p in result.ordered_projects] == ["staged"]
    assert declared.published_stage() == "discovered"
    # Asking again for no registration composes nothing more; neither does the
    # non-forcing probe.
    assert bs.is_bootstrapped()
    again = bs.discover_only()
    assert again.projects is result.projects
    assert again.ordered_projects is result.ordered_projects
    assert again.errors == result.errors
    assert again.errors is not result.errors
    assert not sentinel.exists()


@pytest.mark.parametrize("reader", ["compose", "get_projects", "get_ordered_projects"])
def test_a_registered_world_reader_resumes_a_discovered_composition(tmp_path, monkeypatch, reader):
    """A reader below the root wants the registered world: it runs the init modules then."""
    from otto import declared

    project, sentinel = _sentinel_project(tmp_path)
    monkeypatch.setenv("OTTOPATH", project)
    discovered = bs.discover_only()

    getattr(declared, reader)()

    assert sentinel.exists()
    assert declared.published_stage() == "complete"
    assert declared.compose().projects is discovered.projects


def test_a_full_bootstrap_resumes_a_discovered_composition(tmp_path, monkeypatch):
    """The registered world, when asked for, is phase 2 over the projects already discovered."""
    from otto import declared

    project, sentinel = _sentinel_project(tmp_path)
    monkeypatch.setenv("OTTOPATH", project)
    calls: list[int] = []
    real_discover = config_project.discover

    def counted():
        calls.append(1)
        return real_discover()

    monkeypatch.setattr(config_project, "discover", counted)
    discovered = bs.discover_only()

    result = bs.bootstrap()

    assert sentinel.exists()
    assert len(calls) == 1, "discovery ran again"
    assert result.projects is discovered.projects
    assert declared.published_stage() == "complete"
    assert bs.bootstrap() is result


def test_a_discovered_composition_reports_init_failures_only_once_resumed(tmp_path, monkeypatch):
    """No init module runs, so none can fail: its error is the resumed composition's alone."""
    project = _write_project_with_init_module(tmp_path, "failing", "raise ImportError('gone')\n")
    monkeypatch.setenv("OTTOPATH", project)

    discovered = bs.discover_only()
    assert discovered.errors == []

    result = bs.bootstrap()
    assert len(result.errors) == 1
    assert "failed to load failing_init" in str(result.errors[0])
    assert discovered.errors == [], "resuming changed the discovered result"


def test_discovery_only_after_a_full_composition_has_discovery_errors(tmp_path, monkeypatch):
    """The registered world's projects, judged by discovery: an init module's error is not one."""
    project = _write_project_with_init_module(tmp_path, "failing", "raise ImportError('gone')\n")
    monkeypatch.setenv("OTTOPATH", project)

    full = bs.bootstrap()
    assert len(full.errors) == 1

    discovered = bs.discover_only()
    assert discovered.errors == []
    assert discovered.projects is full.projects
    assert full.discovery_errors == []
    assert len(full.errors) == 1, "the view's errors are not the registered world's list"
