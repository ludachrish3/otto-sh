"""Declared products/dev tools: seam adapters, the shell kind, factory wiring.

Parametrized over BOTH seams wherever the behavior must be identical — the
spec's "products and tools are handled the same way" enforced structurally.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from otto.declared import DeclaredEntry
from otto.host import dev_tool as dev_tool_mod
from otto.host import product as product_mod
from otto.host.element import Element
from otto.registry import resolved
from tests._fixtures.bootstrap_seam import publish_projects
from tests._fixtures.fake_project import fake_project

SEAMS = [
    pytest.param(
        SimpleNamespace(
            mod=product_mod,
            kinds=product_mod.PRODUCT_KINDS,
            register_kind=product_mod.register_product_kind,
            apply_declared=product_mod.apply_declared_products,
            apply_providers=product_mod.apply_product_providers,
            register_provider=product_mod.register_product_provider,
            attr="products",
            seam="products",
            entries_attr="declared_products",
        ),
        id="products",
    ),
    pytest.param(
        SimpleNamespace(
            mod=dev_tool_mod,
            kinds=dev_tool_mod.DEV_TOOL_KINDS,
            register_kind=dev_tool_mod.register_dev_tool_kind,
            apply_declared=dev_tool_mod.apply_declared_dev_tools,
            apply_providers=dev_tool_mod.apply_dev_tool_providers,
            register_provider=dev_tool_mod.register_dev_tool_provider,
            attr="dev_tools",
            seam="dev_tools",
            entries_attr="declared_dev_tools",
        ),
        id="dev_tools",
    ),
]


def _host(**attrs):
    attrs.setdefault("products", [])
    # Ingest records a provider instance dropped for a taken name here.
    attrs.setdefault("shadowed_products", [])
    attrs.setdefault("shadowed_dev_tools", [])
    attrs.setdefault("dev_tools", [])
    attrs.setdefault("id", "h1")
    attrs.setdefault("source_lab", "")
    return SimpleNamespace(**attrs)


def _entry(name, seam, kind="toy", match=None, **params):
    return DeclaredEntry(
        name=name,
        kind=kind,
        seam=seam,
        owner="declrepo",
        base_dir=Path("/project"),
        match=match or {},
        params=params,
    )


def _toy(entry, host):
    return SimpleNamespace(name=entry.name, owner=None, params=entry.params)


@pytest.fixture(params=SEAMS)
def seam(request, monkeypatch):
    s = request.param
    # Through the public wrapper, not s.kinds.register(...) directly — a
    # wrapper that registered into the WRONG seam's registry must be caught
    # here. Dropped by the suite-wide registry isolation fixture regardless
    # (tests/conftest.py restores every table around every test).
    s.register_kind("toy", _toy)
    s.declared = []
    s.seam_attr_calls = []

    def _stub(host, seam_attr):
        s.seam_attr_calls.append(seam_attr)
        return list(s.declared)

    # apply_declared_* reads declared_for_host through its own module binding.
    monkeypatch.setattr(s.mod, "declared_for_host", _stub)
    return s


def test_declared_entry_attaches_with_owner(seam):
    seam.declared.append(_entry("fw", seam.seam))
    host = _host()
    seam.apply_declared(host)
    attached = getattr(host, seam.attr)
    assert [(a.name, a.owner) for a in attached] == [("fw", "declrepo")]
    # Pins the seam_attr literal each apply loop passes to declared_for_host —
    # swapping "declared_products"/"declared_dev_tools" between the two loops
    # must fail here (the stub ignores the value, so nothing else catches it).
    assert seam.seam_attr_calls == [seam.entries_attr]


def test_declared_never_touches_the_other_seams_list(seam):
    seam.declared.append(_entry("fw", seam.seam))
    host = _host()
    seam.apply_declared(host)
    other = "dev_tools" if seam.attr == "products" else "products"
    assert getattr(host, other) == []


def test_preexisting_name_blocks_a_declared_entry(seam):
    pre = SimpleNamespace(name="fw", owner=None)
    seam.declared.append(_entry("fw", seam.seam))
    host = _host(**{seam.attr: [pre]})
    seam.apply_declared(host)
    attached = getattr(host, seam.attr)
    assert attached == [pre]
    assert pre.owner is None


def test_a_declared_name_also_returned_by_a_provider_is_refused_at_the_chokepoint(seam):
    from otto.registry import registering_project

    seam.declared.append(_entry("fw", seam.seam))
    with registering_project("coderepo"):
        seam.register_provider(lambda host: [SimpleNamespace(name="fw", owner=None)])
    host = _host()
    seam.apply_declared(host)
    with pytest.raises(
        ValueError,
        match=(
            rf"\[\[{seam.seam}\]\] 'fw' \(project declrepo\) is also defined by provider "
            r".*\(project coderepo\)"
        ),
    ):
        seam.apply_providers(host)


def test_two_declared_entries_same_name_first_in_order_wins(seam):
    # Cross-project ordering is load-bearing: declared_for_host concatenates
    # projects in a fixed order, and KindBuilder.build's first-match-wins must
    # respect that order, not e.g. registration/kind order or last-wins.
    first = _entry("fw", seam.seam)
    second = DeclaredEntry(
        name="fw",
        kind="toy",
        seam=seam.seam,
        owner="otherrepo",
        base_dir=Path("/other"),
        match={},
        params={},
    )
    seam.declared.append(first)
    seam.declared.append(second)
    host = _host()
    seam.apply_declared(host)
    attached = getattr(host, seam.attr)
    assert [(a.name, a.owner) for a in attached] == [("fw", "declrepo")]


# ── the built-in "shell" kind ────────────────────────────────────────────────

from otto.host import shell_kind  # noqa: F401 — import registers the kind
from otto.result import Result
from otto.utils import Status


def _shell_entry(seam="products", **params):
    params.setdefault("artifact", "build/fw.bin")
    return _entry("fw", seam, kind="shell", **params)


class _RunHost(SimpleNamespace):
    """Host double recording run()/put() calls; run returns a canned Result."""

    def __init__(self, *, run_status=Status.Success, **attrs):
        attrs.setdefault("products", [])
        super().__init__(**attrs)
        self.run_calls: list = []
        self.put_calls: list = []
        self._run_status = run_status

    async def run(self, cmds, **kwargs):
        self.run_calls.append(cmds)
        return Result(status=self._run_status)

    async def put(self, src_files, dest_dir, mode=None, user=None):
        self.put_calls.append((src_files, dest_dir))
        return Result(status=Status.Success)


@pytest.mark.parametrize("registry", [product_mod.PRODUCT_KINDS, dev_tool_mod.DEV_TOOL_KINDS])
def test_shell_kind_is_registered_in_both_seams(registry):
    assert "shell" in registry
    assert "file" not in registry


def test_shell_kind_anchors_the_artifact_and_names_the_entry():
    built = resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(_shell_entry(), _host())
    assert built.artifact == Path("/project/build/fw.bin")  # base_dir-anchored
    assert built.name == "fw"
    assert built.stage_dir == Path()


def test_shell_kind_absolute_artifact_passes_through():
    built = resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(
        _shell_entry(artifact="/abs/fw.bin", stage_dir="/opt/fw"), _host()
    )
    assert built.artifact == Path("/abs/fw.bin")
    assert built.stage_dir == Path("/opt/fw")


@pytest.mark.parametrize(
    ("params", "fragment"),
    [
        ({}, "artifact"),  # required param missing
        ({"artifact": "a", "artefact": "b"}, "artefact"),  # typo'd param named loudly
        ({"artifact": 7}, "artifact"),  # wrong type
    ],
)
def test_shell_kind_rejects_bad_params_naming_entry_and_seam(params, fragment):
    entry = _entry("fw", "products", kind="shell", **params)
    with pytest.raises(ValueError, match=rf"(?s)\[\[products\]\].*'fw'.*{fragment}"):
        resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(entry, _host())


@pytest.mark.asyncio
async def test_shell_kind_stage_puts_the_artifact():
    built = resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(
        _shell_entry(stage_dir="/opt"), _host()
    )
    host = _RunHost()
    result = await built.stage(host)
    assert result.status is Status.Success
    assert host.put_calls == [(Path("/project/build/fw.bin"), Path("/opt"))]


@pytest.mark.asyncio
async def test_shell_kind_command_defaults_are_honest():
    built = resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(_shell_entry(), _host())
    host = _RunHost()
    assert (await built.install(host)).status is Status.Success  # no-op success
    assert (await built.uninstall(host)).status is Status.Success  # no-op success
    assert await built.is_installed(host) is False  # no check => assume absent
    assert host.run_calls == []


@pytest.mark.asyncio
async def test_shell_kind_commands_run_on_the_host():
    built = resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(
        _shell_entry(
            install="opkg install fw", uninstall="opkg remove fw", check="test -f /opt/fw"
        ),
        _host(),
    )
    ok = _RunHost(run_status=Status.Success)
    assert (await built.install(ok)).status is Status.Success
    assert await built.is_installed(ok) is True
    assert (await built.uninstall(ok)).status is Status.Success
    assert ok.run_calls == ["opkg install fw", "test -f /opt/fw", "opkg remove fw"]
    failing = _RunHost(run_status=Status.Failed)
    assert await built.is_installed(failing) is False
    # The command's Result comes back UNCHANGED, not re-wrapped as success —
    # a mutation that swallows run()'s status and always returns Success
    # must fail here.
    assert (await built.install(_RunHost(run_status=Status.Failed))).status is Status.Failed
    assert (await built.uninstall(_RunHost(run_status=Status.Failed))).status is Status.Failed


# ── factory chokepoint ───────────────────────────────────────────────────────


def _factory_world():
    """A scoped fake project declaring one product and one dev tool for ``probe-box.*``."""

    product_entry = DeclaredEntry(
        name="fw",
        kind="shell",
        seam="products",
        owner="declrepo",
        base_dir=Path("/project"),
        match={"id": "probe-box.*"},
        params={"artifact": "build/fw.bin"},
    )
    dev_tool_entry = DeclaredEntry(
        name="probe",
        kind="shell",
        seam="dev_tools",
        owner="declrepo",
        base_dir=Path("/project"),
        match={"id": "probe-box.*"},
        params={"artifact": "tools/probe.sh"},
    )
    project = fake_project(
        "declrepo",
        project_scope=_scope_for_factory(["somelab"]),
        declared_products=[product_entry],
        declared_dev_tools=[dev_tool_entry],
    )
    publish_projects([project])


def _factory_host():
    from otto.host.factory import create_host_from_dict

    return create_host_from_dict(
        {
            "os_type": "unix",
            "ip": "10.0.0.9",
            "creds": [{"login": "admin", "password": "admin"}],
        },
        lab_name="somelab",
        element=Element(name="probe-box"),
    )


def test_factory_applies_declared_entries_alongside_providers_after_the_lab_stamp(monkeypatch):
    """End to end: a fake project's [[products]]/[[dev_tools]] entries land on a
    factory-built host next to differently-named provider instances on BOTH
    seams, and the gate saw the stamped lab.

    Kills: (a) omitting either apply_declared_* call; (c) placing either above
    the source_lab stamp (the gate would judge "" and this scoped project would be
    skipped, attaching nothing). Symmetric over both seams.
    """
    from otto.registry import registering_project

    _factory_world()
    with registering_project("coderepo"):
        product_mod.register_product_provider(
            lambda host: [
                SimpleNamespace(name="extra", owner=None, cov_dir="/tmp/extra", uses_cov_dir=True)
            ]
        )
        dev_tool_mod.register_dev_tool_provider(
            lambda host: [SimpleNamespace(name="extra-tool", owner=None)]
        )

    host = _factory_host()

    fw, extra = host.products
    assert [(fw.name, fw.owner), (extra.name, extra.owner)] == [
        ("fw", "declrepo"),
        ("extra", "coderepo"),
    ]
    assert fw.artifact == Path("/project/build/fw.bin")
    probe, extra_tool = host.dev_tools
    assert [(probe.name, probe.owner), (extra_tool.name, extra_tool.owner)] == [
        ("probe", "declrepo"),
        ("extra-tool", "coderepo"),
    ]
    assert probe.artifact == Path("/project/tools/probe.sh")


@pytest.mark.parametrize(("seam_name", "name"), [("products", "fw"), ("dev_tools", "probe")])
def test_factory_refuses_a_provider_name_a_declared_entry_holds(monkeypatch, seam_name, name):
    """The refusal needs the declared loop to run BEFORE the provider loop on each seam.

    Kills (b): placing either apply_declared_* after its provider apply — the
    provider would attach first, the declared instance would be skipped as a
    duplicate, and nothing would raise.
    """
    from otto.registry import registering_project

    _factory_world()
    with registering_project("coderepo"):
        if seam_name == "products":
            product_mod.register_product_provider(
                lambda host: [SimpleNamespace(name=name, owner=None)]
            )
        else:
            dev_tool_mod.register_dev_tool_provider(
                lambda host: [SimpleNamespace(name=name, owner=None)]
            )

    with pytest.raises(
        ValueError, match=rf"\[\[{seam_name}\]\] '{name}' \(project declrepo\) is also"
    ):
        _factory_host()


def _scope_for_factory(labs):
    import re as _re

    from otto.config.scope import ProjectScopeConfig

    return ProjectScopeConfig(
        lab_patterns=[_re.compile(p) for p in labs],
        host_patterns=[_re.compile(".*")],
    )


# ---------------------------------------------------------------------------
# shell kind: coverage params + placeholders  (spec 2026-09-16 §5)
# ---------------------------------------------------------------------------


def test_shell_kind_reads_cov_dir_and_debug_globs():
    built = resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(
        _shell_entry(cov_dir="/var/cov/fw", debug_log_globs=["/var/log/fw/*.log"]), _host()
    )
    assert built.cov_dir == "/var/cov/fw"
    assert built.debug_log_globs == ["/var/log/fw/*.log"]


def test_cov_dir_stays_legal_in_install_and_check():
    built = resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(
        _shell_entry(
            cov_dir="/var/cov/fw",
            install="GCOV_PREFIX={cov_dir} ./{name} &",
            check="test -d {cov_dir}",
            uninstall="pkill {name}",
        ),
        _host(),
    )
    assert built.install_cmd == "GCOV_PREFIX=/var/cov/fw ./fw &"
    assert built.check_cmd == "test -d /var/cov/fw"
    assert built.uninstall_cmd == "pkill fw"


def _class_entry(**params):
    """A ``class =`` products entry: the same shell parsing as ``kind = "shell"``."""
    params.setdefault("artifact", "build/fw.bin")
    return DeclaredEntry(
        name="fw",
        kind=None,
        seam="products",
        owner="declrepo",
        base_dir=Path("/project"),
        match={},
        params=params,
        cls="tests._fixtures.class_products:OverridesInstall",
    )


def _build_shell(**params):
    return resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(_shell_entry(**params), _host())


def _build_class(**params):
    from otto.host import shell_kind as shell_kind_mod

    return shell_kind_mod.build_product_class(_class_entry(**params), _host())


@pytest.mark.parametrize("build", [_build_shell, _build_class], ids=["shell", "class"])
def test_cov_dir_in_uninstall_is_refused_by_name_with_the_hint(build):
    # Uninstall unloads; it never touches coverage data (#777). A bare KeyError
    # from format_map would name nothing, so the walk refuses it first.
    with pytest.raises(ValueError, match=r"'uninstall'") as caught:
        build(uninstall="rm -rf {cov_dir}")
    message = str(caught.value)
    assert "[[products]] 'fw'" in message
    assert "{cov_dir}" in message
    assert "valid: {name}, {gcov_prefix_strip} " in message
    assert "otto run cleanup" in message


def test_an_escaped_cov_dir_in_uninstall_is_literal():
    assert _build_shell(uninstall="echo {{cov_dir}}").uninstall_cmd == "echo {cov_dir}"


def test_install_lists_every_placeholder():
    with pytest.raises(
        ValueError, match=r"valid: \{cov_dir\}, \{name\}, \{gcov_prefix_strip\} "
    ) as caught:
        _build_shell(install="echo {x}")
    assert "otto run cleanup" not in str(caught.value)


def test_shell_kind_substitutes_the_default_cov_dir_when_unset():
    built = resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(
        _shell_entry(install="GCOV_PREFIX={cov_dir} ./fw"), _host()
    )
    assert built.install_cmd == "GCOV_PREFIX=/tmp/fw ./fw"


def test_shell_kind_unknown_placeholder_names_entry_valid_names_and_escape():
    entry = _entry("fw", "products", kind="shell", artifact="a", install="awk '{print $1}'")
    with pytest.raises(
        ValueError, match=r"(?s)\[\[products\]\].*'fw'.*install.*cov_dir.*name.*\{\{"
    ):
        resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(entry, _host())


def test_shell_kind_escaped_braces_are_literal():
    built = resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(
        _shell_entry(install="awk '{{print $1}}' {cov_dir}"), _host()
    )
    assert built.install_cmd == "awk '{print $1}' /tmp/fw"


@pytest.mark.parametrize(
    "placeholder",
    ["{cov_dir!r}", "{cov_dir:>12}", "{name.upper}", "{cov_dir[1]}", "{}", "{0}"],
)
def test_shell_kind_rejects_conversions_specs_attrs_and_positional_fields(placeholder):
    # format_map alone validates only the root field name — a conversion,
    # format spec, attribute/index access, or a positional/empty field all
    # pass it silently and would rewrite the command run on the host.
    entry = _entry("fw", "products", kind="shell", artifact="a", install=placeholder)
    with pytest.raises(
        ValueError, match=r"(?s)\[\[products\]\].*'fw'.*install.*cov_dir.*name.*\{\{"
    ):
        resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(entry, _host())


@pytest.mark.parametrize("key", ["uninstall", "check"])
def test_shell_kind_unknown_placeholder_error_names_uninstall_and_check_too(key):
    entry = _entry("fw", "products", kind="shell", artifact="a", **{key: "{cov_dir!r}"})
    with pytest.raises(
        ValueError, match=rf"(?s)\[\[products\]\].*'fw'.*{key}.*cov_dir.*name.*\{{\{{"
    ):
        resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(entry, _host())


@pytest.mark.parametrize("command", ["echo {", "sed 's/}//'"])
def test_shell_kind_unbalanced_brace_gets_the_named_error_not_a_bare_stdlib_one(command):
    # string.Formatter().parse() is a lazy generator that itself raises a
    # raw, unnamed ValueError ("Single '{'/'}' encountered...") on an
    # unbalanced brace — that must still surface the named [[seam]] 'name':
    # 'key' ... valid: {cov_dir}, {name} ... {{ escape grammar, not the bare
    # stdlib message.
    entry = _entry("fw", "products", kind="shell", artifact="a", install=command)
    with pytest.raises(
        ValueError, match=r"(?s)\[\[products\]\].*'fw'.*install.*cov_dir.*name.*\{\{"
    ):
        resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(entry, _host())


def test_shell_kind_dev_tools_get_no_substitution_and_no_coverage_params():
    tool = _entry("probe", "dev_tools", kind="shell", artifact="p.sh", install="awk '{print $1}'")
    built = resolved(dev_tool_mod.DEV_TOOL_KINDS.get("shell").factory)(tool, _host())
    assert built.install_cmd == "awk '{print $1}'"  # untouched
    for key in ("cov_dir", "debug_log_globs", "instrumented"):
        bad = _entry("probe", "dev_tools", kind="shell", artifact="p.sh", **{key: "x"})
        with pytest.raises(
            ValueError, match=rf"(?s)\[\[dev_tools\]\].*'probe'.*{key}.*no coverage"
        ):
            resolved(dev_tool_mod.DEV_TOOL_KINDS.get("shell").factory)(bad, _host())


@pytest.mark.parametrize(("value", "expected"), [(True, True), (False, False)])
def test_shell_kind_instrumented_param_overrides_the_scan(tmp_path, value, expected):
    built = resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(
        _shell_entry(artifact=str(tmp_path / "absent.tar"), instrumented=value), _host()
    )
    assert built.instrumented() is expected


def test_shell_kind_instrumented_false_overrides_a_positive_scan(tmp_path):
    # The override must beat the scan in BOTH directions, not just when the
    # scan is unknown (absent artifact) — an instrumented=False build whose
    # artifact happens to carry a stray ``.gcda`` marker must still say False.
    art = tmp_path / "fw.bin"
    art.write_bytes(b"\0.gcda\0")
    built = resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(
        _shell_entry(artifact=str(art), instrumented=False), _host()
    )
    assert built.instrumented() is False


def test_shell_kind_instrumented_true_overrides_a_negative_scan(tmp_path):
    art = tmp_path / "fw.bin"
    art.write_bytes(b"clean build, no markers here")
    built = resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(
        _shell_entry(artifact=str(art), instrumented=True), _host()
    )
    assert built.instrumented() is True


def test_shell_kind_without_instrumented_param_scans(tmp_path):
    art = tmp_path / "fw.bin"
    art.write_bytes(b"\0.gcda\0")
    built = resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(
        _shell_entry(artifact=str(art)), _host()
    )
    assert built.instrumented() is True


@pytest.mark.parametrize(
    ("params", "fragment"),
    [
        ({"artifact": "a", "cov_dir": 7}, "cov_dir"),
        ({"artifact": "a", "debug_log_globs": "not-a-list"}, "debug_log_globs"),
        ({"artifact": "a", "instrumented": "yes"}, "instrumented"),
    ],
)
def test_shell_kind_rejects_bad_coverage_param_types(params, fragment):
    entry = _entry("fw", "products", kind="shell", **params)
    with pytest.raises(ValueError, match=rf"(?s)\[\[products\]\].*'fw'.*{fragment}"):
        resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(entry, _host())


def test_shell_kind_rejects_an_empty_cov_dir():
    # An empty string passes the plain str-type check but would otherwise
    # diverge from the substituted default: the field stays "" (falsy) while
    # {cov_dir} substitution falls back to /tmp/<name> — silently mismatched.
    entry = _entry("fw", "products", kind="shell", artifact="a", cov_dir="")
    with pytest.raises(ValueError, match=r"(?s)\[\[products\]\].*'fw'.*cov_dir"):
        resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(entry, _host())


def test_shell_kind_unknown_param_message_lists_the_new_names():
    entry = _entry("fw", "products", kind="shell", artifact="a", bogus=1)
    with pytest.raises(
        ValueError,
        match=(
            r"kind 'shell' got unknown param\(s\).*"
            r"valid: artifact, stage_dir, install_dir, install, uninstall, check, "
            r"cov_dir, debug_log_globs, instrumented"
        ),
    ):
        resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(entry, _host())


# ── the retired `dest_dir` spelling (issue #368) ─────────────────────────────


@pytest.mark.parametrize("seam", ["products", "dev_tools"])
def test_shell_kind_refuses_the_retired_dest_dir_key_naming_stage_dir(seam):
    """An old lab fails loudly rather than silently staging somewhere else.

    Falling through to the generic unknown-param message would be enough to
    stop the load, but not enough to say what to write instead — and the
    whole point of the rename is that the artifact moves.
    """
    entry = _entry("fw", seam, kind="shell", artifact="a", dest_dir="/opt/fw")
    with pytest.raises(ValueError, match=r"(?s)'fw'.*'dest_dir'.*'stage_dir'"):
        resolved(product_mod.PRODUCT_KINDS.get("shell").factory)(entry, _host())
