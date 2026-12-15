"""The options guide's example still does what the page says.

``docs/setup/options-classes.md`` includes its snippets from
``docs/examples/options/acme_options.py``. This file loads that example by
path and runs its product hook, so the page cannot drift from code that works:
``--debug-level 3`` on a run command reaches ``Agent.install``, and so does
``--channel beta`` on ``otto run install``.

The example registers ``Acme`` (and an instruction) at import; the root
conftest's registry isolation removes them again after each test.
"""

import importlib.machinery
import importlib.util
import re
import sys
import tempfile
import types
import warnings
from pathlib import Path

import pytest
import tomli

import otto
from otto.context import reset_context, set_context
from otto.models.settings import DeclaredEntrySpec
from otto.params import OPTIONS, covering, options_key, registrations, verbs_for
from otto.result import CommandResult, Result, Results
from otto.utils import Status
from tests._fixtures.declared_lists import list_objects
from tests._fixtures.paths import CHECKOUT_ROOT

_EXAMPLE = CHECKOUT_ROOT / "docs" / "examples" / "options" / "acme_options.py"
_PAGE = CHECKOUT_ROOT / "docs" / "setup" / "options-classes.md"
_MODULE = "acme_options_example"


class _FakeHost:
    """A host that records what it was asked to run."""

    def __init__(self) -> None:
        self.ran: list[str] = []

    async def run(self, cmd: str) -> Result:
        self.ran.append(cmd)
        return Result(status=Status.Success)


@pytest.fixture
def example():
    """Import the example file by path, as its project's init module would be."""
    spec = importlib.util.spec_from_file_location(_MODULE, _EXAMPLE)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE] = module
    try:
        # The example's `ensure` marker is registered by otto's pytest plugin
        # under `otto test`; this suite does not load that plugin.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", pytest.PytestUnknownMarkWarning)
            spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(_MODULE, None)


def _page_entry() -> "dict[str, object]":
    """The page's ``.otto/products.jsonnet`` entry for ``agent``, rendered as otto renders it."""
    page = _PAGE.read_text(encoding="utf-8")
    blocks = re.findall(r"^```(\w+)\n(.*?)^```$", page, re.MULTILINE | re.DOTALL)
    (listed,) = [text for language, text in blocks if language == "jsonnet" and ":Agent" in text]
    # A project that declares a product must scope itself, or otto exits 1 at startup:
    # the page's settings block right after the list says so.
    following = blocks[[text for _, text in blocks].index(listed) + 1]
    assert following[0] == "toml"
    assert tomli.loads(following[1])["project"]["lab_patterns"]
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "products.jsonnet"
        path.write_text(listed, encoding="utf-8")
        (table,) = list_objects(path)
    return table


def _agent(example):
    """Build the page's entry as the registry builds a ``class`` entry, from the example."""
    spec = DeclaredEntrySpec.model_validate(_page_entry())
    entry = spec.to_runtime(owner="my-lab", base_dir=CHECKOUT_ROOT, seam="products")
    assert entry.cls == "my_lab_instructions.products:Agent"
    return example.Agent.from_entry(entry, _FakeHost())  # ty: ignore[invalid-argument-type]


def test_the_pages_entry_builds_the_example_class_and_keeps_its_declared_hooks(example):
    """``Agent`` replaces only ``install``: the entry's check and uninstall still drive the rest."""
    agent = _agent(example)
    assert isinstance(agent, example.Agent)
    assert agent.name == "agent"
    assert agent.artifact.name == "agent.tar.gz"
    assert str(agent.stage_dir) == "/opt/agent"
    assert (agent.check_cmd, agent.uninstall_cmd, agent.install_cmd) == (
        "agent-status",
        "agent-uninstall",
        None,
    )
    assert [
        h for h in ("stage", "install", "uninstall", "is_installed") if h in vars(example.Agent)
    ] == ["install"]


@pytest.mark.asyncio
async def test_the_debug_level_reaches_the_install_hook_from_a_run_flag(example, make_otto_context):
    ctx = make_otto_context()
    binding = set_context(ctx)
    try:
        ctx.bind_verb_options(verb="run", kwargs={"debug_level": 3})
        host = _FakeHost()
        await _agent(example).install(host)
    finally:
        reset_context(binding)
    assert host.ran == ["agent-install /opt/agent/agent.tar.gz --log-level 3 --channel stable"]


class _HomeHost(_FakeHost):
    """A host whose entry left ``stage_dir`` out: the file is staged in its login home."""

    id = "h1"
    default_dest_dir = Path()
    products = ()

    async def login_home(self) -> Path:
        return Path("/home/u")


@pytest.mark.asyncio
async def test_without_a_stage_dir_the_install_names_the_file_in_the_login_home(
    example, make_otto_context
):
    """``staged_path`` asks the host, so the example is right when the entry omits ``stage_dir``."""
    table = {k: v for k, v in _page_entry().items() if k != "stage_dir"}
    spec = DeclaredEntrySpec.model_validate(table)
    entry = spec.to_runtime(owner="my-lab", base_dir=CHECKOUT_ROOT, seam="products")
    host = _HomeHost()
    agent = example.Agent.from_entry(entry, host)  # ty: ignore[invalid-argument-type]
    binding = set_context(make_otto_context())
    try:
        await agent.install(host)  # ty: ignore[invalid-argument-type]
    finally:
        reset_context(binding)
    assert host.ran == ["agent-install /home/u/agent.tar.gz --log-level 0 --channel stable"]


@pytest.mark.asyncio
async def test_the_channel_reaches_the_install_hook_from_a_run_install_flag(
    example, make_otto_context
):
    ctx = make_otto_context()
    binding = set_context(ctx)
    try:
        ctx.bind_verb_options(
            verb="run", command="install", kwargs={"debug_level": 3, "channel": "beta"}
        )
        host = _FakeHost()
        await _agent(example).install(host)
    finally:
        reset_context(binding)
    assert host.ran == ["agent-install /opt/agent/agent.tar.gz --log-level 3 --channel beta"]


@pytest.mark.asyncio
async def test_under_another_command_the_hook_reads_the_channels_default(
    example, make_otto_context
):
    """``otto run status`` offers ``--debug-level``, not ``--channel``: the hook reads "stable"."""
    ctx = make_otto_context()
    binding = set_context(ctx)
    try:
        ctx.bind_verb_options(verb="run", command="status", kwargs={"debug_level": 3})
        host = _FakeHost()
        await _agent(example).install(host)
    finally:
        reset_context(binding)
    assert host.ran == ["agent-install /opt/agent/agent.tar.gz --log-level 3 --channel stable"]


@pytest.mark.asyncio
async def test_the_same_read_works_in_a_block_with_no_context(example):
    host = _FakeHost()
    with otto.use_options(example.Acme(debug_level=3)):
        await _agent(example).install(host)
        await example.AcmeHost.restart_agent(host)
    assert host.ran == [
        "agent-install /opt/agent/agent.tar.gz --log-level 3 --channel stable",
        "agent-restart --log-level 3",
    ]


@pytest.mark.asyncio
async def test_with_nothing_given_the_hook_reads_the_default(example):
    host = _FakeHost()
    await _agent(example).install(host)
    assert host.ran == ["agent-install /opt/agent/agent.tar.gz --log-level 0 --channel stable"]


class _FleetHost:
    """A fleet host: records each command and answers ``run`` with a real ``Results``.

    ``agent-ctl log-level`` reads back *level*, the level the agent logs at.
    """

    def __init__(self, host_id: str, level: str) -> None:
        self.id = host_id
        self.level = level
        self.ran: list[str] = []

    async def run(self, cmd: str) -> Results:
        self.ran.append(cmd)
        value = self.level if cmd == "agent-ctl log-level" else ""
        item = CommandResult(status=Status.Success, output=value, command=cmd, retcode=0)
        return Results.collect(items=[item])


def _fleet(example, monkeypatch, level: str) -> "list[_FleetHost]":
    hosts = [_FleetHost("router1", level), _FleetHost("router2", level)]
    monkeypatch.setattr(example, "all_hosts", lambda: hosts)
    return hosts


@pytest.mark.asyncio
async def test_the_test_example_checks_every_host_at_the_given_level(
    example, monkeypatch, make_otto_context
):
    hosts = _fleet(example, monkeypatch, "3")
    with otto.use_options(example.Acme(debug_level=3)):
        await example.TestAgent().test_agent_logs_at_the_debug_level(make_otto_context())
    assert [h.ran for h in hosts] == [["agent-ctl log-level"]] * 2


@pytest.mark.asyncio
async def test_the_test_examples_assertion_fails_on_a_host_at_another_level(
    example, monkeypatch, make_otto_context
):
    """The example's own assertion runs: a host logging at 0 under level 3 fails it."""
    _fleet(example, monkeypatch, "0")
    with otto.use_options(example.Acme(debug_level=3)), pytest.raises(AssertionError):
        await example.TestAgent().test_agent_logs_at_the_debug_level(make_otto_context())


@pytest.mark.asyncio
async def test_the_instruction_example_sets_the_level_on_every_host(
    example, monkeypatch, make_otto_context
):
    hosts = _fleet(example, monkeypatch, "3")
    with otto.use_options(example.Acme(debug_level=3)):
        await example.set_log_level(make_otto_context())
    assert [h.ran for h in hosts] == [["agent-ctl log-level 3"]] * 2


def test_the_class_is_registered_for_every_command(example):
    assert verbs_for(example.Acme) == [otto.EVERY_VERB]


def test_it_covers_host_install_too(example):
    assert [r.key for r in covering(("host", "install"))] == [options_key(example.Acme)]


@pytest.mark.asyncio
async def test_the_debug_level_reaches_the_install_hook_from_a_host_install_flag(
    example, make_otto_context
):
    ctx = make_otto_context()
    binding = set_context(ctx)
    try:
        ctx.bind_verb_options(verb="host", command="install", kwargs={"debug_level": 3})
        host = _FakeHost()
        await _agent(example).install(host)
    finally:
        reset_context(binding)
    assert host.ran == ["agent-install /opt/agent/agent.tar.gz --log-level 3 --channel stable"]


def test_the_one_instruction_class_is_registered_for_run_install(example):
    assert verbs_for(example.AcmeInstall) == ["run install"]


def test_it_covers_run_install_and_not_run_status(example):
    assert [r.key for r in covering(("run", "install"))] == [
        options_key(example.Acme),
        options_key(example.AcmeInstall),
    ]
    assert [r.key for r in covering(("run", "status"))] == [options_key(example.Acme)]


def test_every_snippet_marker_the_page_includes_exists_once():
    page = _PAGE.read_text(encoding="utf-8")
    source = _EXAMPLE.read_text(encoding="utf-8")
    assert "../examples/options/acme_options.py" in page
    markers = re.findall(r':(?:start-after|end-before): "(# doc: (?:begin|end) [\w-]+)"', page)
    names = {m.split()[-1] for m in markers}
    assert names == {
        "project-wide",
        "one-instruction",
        "product",
        "host-method",
        "test",
        "instruction",
    }
    for name in names:
        for marker in (f"# doc: begin {name}", f"# doc: end {name}"):
            assert marker in markers, f"the page does not use {marker!r}"
            assert len(re.findall(rf"^\s*{re.escape(marker)}$", source, re.MULTILINE)) == 1, marker


def _product_snippet() -> "list[str]":
    """The ``product`` snippet's lines, as the page's includes see them."""
    source = _EXAMPLE.read_text(encoding="utf-8").splitlines()
    begin = next(i for i, line in enumerate(source) if line.strip() == "# doc: begin product")
    end = next(i for i, line in enumerate(source) if line.strip() == "# doc: end product")
    return source[begin + 1 : end]


def test_step_two_shows_the_hook_without_the_step_three_read():
    """Step 2 drops snippet line 8, the one read of ``AcmeInstall``; step 3 highlights it."""
    page = _PAGE.read_text(encoding="utf-8")
    includes = re.findall(
        r"^```\{literalinclude\}[^\n]*\n:language: python\n"
        r':start-after: "# doc: begin product"\n:end-before: "# doc: end product"\n(.*?)^```',
        page,
        re.MULTILINE | re.DOTALL,
    )
    assert [":lines: 1-7,9" in i for i in includes] == [True, False]
    assert ":emphasize-lines: 8" in includes[1]
    snippet = _product_snippet()
    assert snippet[0] == "class Agent(ShellProduct):"
    assert [n for n, line in enumerate(snippet, 1) if "AcmeInstall" in line] == [8]
    shown = [snippet[n - 1] for n in (1, 2, 3, 4, 5, 6, 7, 9)]
    assert "channel" not in "\n".join(shown)
    assert shown[-1].strip() == 'return await host.run(f"agent-install {args}")'


def test_the_validating_fields_block_rejects_a_negative_level_with_the_page_text():
    """The page's ``Field(ge=0)`` class refuses -1 with the message the page prints."""
    from otto.cli.invoke import usage_error_from
    from otto.params import OptionsValidationError, build_options

    page = _PAGE.read_text(encoding="utf-8")
    fences = re.findall(r"^```python\n(.*?)^```$", page, re.MULTILINE | re.DOTALL)
    (source,) = [f for f in fences if "Field(" in f]
    namespace: dict = {}
    exec(compile(source, str(_PAGE), "exec"), namespace)  # noqa: S102
    with pytest.raises(OptionsValidationError, match="debug_level") as caught:
        build_options(namespace["Acme"], {"debug_level": -1})
    shown = "Invalid value: debug_level: Input should be greater than or equal to 0"
    assert shown in page
    assert usage_error_from(caught.value).format_message() == shown


def test_the_value_sources_block_reads_its_variable_and_the_flag_wins(monkeypatch):
    """The page's ``envvar=`` class: the variable sets the value, the flag beats it."""
    import inspect

    import typer
    from typer.testing import CliRunner

    from otto.params import options_params

    page = _PAGE.read_text(encoding="utf-8")
    fences = re.findall(r"^```python\n(.*?)^```$", page, re.MULTILINE | re.DOTALL)
    (source,) = [f for f in fences if 'envvar="ACME_DEBUG"' in f]
    namespace: dict = {}
    exec(compile(source, str(_PAGE), "exec"), namespace)  # noqa: S102
    seen: list[int] = []

    def install(**values: int) -> None:
        seen.append(values["debug_level"])

    install.__signature__ = inspect.Signature(options_params(namespace["Acme"]))  # type: ignore[attr-defined]
    app = typer.Typer()
    app.command()(install)
    monkeypatch.delenv("ACME_DEBUG", raising=False)
    runner = CliRunner()
    cases = (
        ([], {}),
        ([], {"ACME_DEBUG": "3"}),
        (["--debug-level", "1"], {"ACME_DEBUG": "3"}),
    )
    for args, env in cases:
        result = runner.invoke(app, args, env=env)
        assert result.exit_code == 0, result.output
    assert seen == [0, 3, 1]
    assert "`ACME_DEBUG=3 otto run install` then runs as `--debug-level 3` does" in page


_ADVANCED = CHECKOUT_ROOT / "docs" / "setup" / "options-advanced.md"


def _advanced_fence(needle: str) -> str:
    """The one python fence on the advanced page that contains *needle*."""
    page = _ADVANCED.read_text(encoding="utf-8")
    fences = re.findall(r"^```python\n(.*?)^```$", page, re.MULTILINE | re.DOTALL)
    matching = [f for f in fences if needle in f]
    assert len(matching) == 1, needle
    return matching[0]


def test_the_advanced_pages_block_and_replace_example_runs(example, monkeypatch):
    """The page's `use_options` / `dataclasses.replace` block runs as written."""
    monkeypatch.setitem(sys.modules, "my_lab_instructions", example)
    source = _advanced_fence("dataclasses.replace")
    exec(compile(source, str(_ADVANCED), "exec"), {})  # noqa: S102


def test_the_advanced_pages_dev_example_runs():
    """An instance gives its defaults too: the page's `dev` block runs as written."""
    source = _advanced_fence("class HookOptions")
    exec(compile(source, str(_ADVANCED), "exec"), {})  # noqa: S102


_PLUGIN_CLASS = "acme_flash_options:AcmeFlash"


def test_the_advanced_pages_plugin_command_example_runs(monkeypatch):
    """The "Naming commands" block registers its class only when the plugin is installed."""
    source = _advanced_fence("find_spec")
    monkeypatch.delitem(sys.modules, "flash_tools", raising=False)
    exec(compile(source, str(_ADVANCED), "exec"), {})  # noqa: S102
    assert _PLUGIN_CLASS not in OPTIONS

    plugin = types.ModuleType("flash_tools")
    plugin.__spec__ = importlib.machinery.ModuleSpec("flash_tools", None)
    monkeypatch.setitem(sys.modules, "flash_tools", plugin)
    exec(compile(source, str(_ADVANCED), "exec"), {})  # noqa: S102
    assert [r.entries for r in registrations() if r.key == _PLUGIN_CLASS] == [("flash",)]
    assert "acme_flash_options" not in sys.modules
